package com.mk.stockadvisor.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import jakarta.annotation.PostConstruct;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.client.ClientHttpRequestFactory;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClient;

import java.net.http.HttpClient;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 股票元数据服务：腾讯财经单源（GP-A 沪深A股全量 + ETF）常驻抓取，本地快照持久化。
 * <p>
 * 1. 行情快照：腾讯 qt 批量接口（GBK 文本 v_shXXXXXX="字段~..."），每批 50 只逐批抓取，
 *    提取名称/市值/市盈率/市净率/换手/成交额/现价，落盘 data/stock-meta.json；
 * 2. 行业归属：proxy.finance.qq.com 板块接口逐只解析（行业板块代码 012xxx），
 *    每 100 只检查点合并落盘 data/stock-industry.json，重启读文件恢复；
 * 3. 常驻线程按间隔自动刷新（缺快照/到期即刷），页面按钮可手动异步触发；
 * 4. /api/meta 供前端筛选条使用（行业/市场/市值/成交额过滤）。
 */
@Slf4j
@Service
public class StockMetaService {

    /** 腾讯 qt 行情批量接口（GP-A 沪深全量口径；单次最多 50 只，GBK 文本） */
    private static final String QT_URL = "https://qt.gtimg.cn/q=";

    /** 腾讯板块归属接口（返回该股所属板块列表，行业板块代码以 012 开头） */
    private static final String PLATE_URL =
            "https://proxy.finance.qq.com/ifzqgtimg/stock/relate/data/plate?code={code}&market={market}";

    /** qt 行情条目：v_sh600000="1~名称~代码~现价~..." */
    private static final Pattern QT_ENTRY = Pattern.compile("v_(s[hz]\\d{6})=\"([^\"]*)\"");

    /** 行业板块代码（012 开头 + 3 位数字） */
    private static final Pattern INDUSTRY_CODE = Pattern.compile("^012\\d{3}$");

    /** 行情批量抓取每批只数 */
    private static final int BATCH = 50;

    /** 行情快照最低有效条数（低于视为接口异常，放弃本轮更新） */
    private static final int MIN_QUOTE_STOCKS = 3000;

    /** 行业抓取进度落盘/日志间隔（只） */
    private static final int CHECKPOINT = 100;

    private static final Path DATA_DIR = resolveDataDir();
    private static final Path META_FILE = DATA_DIR.resolve("stock-meta.json");
    private static final Path INDUSTRY_FILE = DATA_DIR.resolve("stock-industry.json");

    @Value("${stock-meta.quote-interval-ms:432000000}")
    private long quoteIntervalMs;

    @Value("${stock-meta.industry-interval-ms:432000000}")
    private long industryIntervalMs;

    @Value("${stock-meta.request-delay-ms:300}")
    private long requestDelayMs;

    private final MarketDataService marketDataService;

    private final ObjectMapper objectMapper = new ObjectMapper();

    /** symbol -> 腾讯 qt 行情（名称/市值/估值/换手等原始字段） */
    private volatile Map<String, Quote> quotes = Map.of();

    /** symbol -> 行业（板块接口解析，缺省"未分类"） */
    private volatile Map<String, String> industriesBySymbol = Map.of();

    private volatile String quoteDate = "";
    private volatile String industryDate = "";
    private volatile long lastQuoteAt = 0;
    private volatile long lastIndustryAt = 0;

    private final AtomicBoolean quoteRefreshing = new AtomicBoolean(false);
    private final AtomicBoolean industryRefreshing = new AtomicBoolean(false);

    private final RestClient restClient = RestClient.builder()
            .requestFactory(requestFactory())
            .defaultHeader("User-Agent",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                            + " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
            .defaultHeader("Referer", "https://gu.qq.com/")
            .defaultHeader("Accept", "*/*")
            .build();

    public StockMetaService(MarketDataService marketDataService) {
        this.marketDataService = marketDataService;
    }

    /** 启动：先读本地两个快照文件，再起行情/行业两条常驻刷新线程 */
    @PostConstruct
    public void start() {
        loadQuoteFile();
        loadIndustryFile();
        Thread quoteLoop = new Thread(this::quoteLoopForever, "stock-quote-refresh");
        quoteLoop.setDaemon(true);
        quoteLoop.start();
        Thread industryLoop = new Thread(this::industryLoopForever, "stock-industry-refresh");
        industryLoop.setDaemon(true);
        industryLoop.start();
        log.info("[元数据] 腾讯单源常驻任务已启动: 行情间隔{}ms, 行业间隔{}ms, 快照{}只, 行业{}只",
                quoteIntervalMs, industryIntervalMs, quotes.size(), industriesBySymbol.size());
    }

    private void quoteLoopForever() {
        sleepQuiet(30_000);
        while (true) {
            try {
                if (quotes.isEmpty() || System.currentTimeMillis() - lastQuoteAt > quoteIntervalMs) {
                    doRefreshQuotes();
                }
            } catch (Throwable t) {
                log.warn("[元数据] 行情常驻循环失败，10分钟后再试: {}", String.valueOf(t));
            }
            sleepQuiet(300_000);
        }
    }

    private void industryLoopForever() {
        sleepQuiet(60_000);
        while (true) {
            try {
                if (System.currentTimeMillis() - lastIndustryAt > industryIntervalMs) {
                    doRefreshIndustries();
                }
            } catch (Throwable t) {
                log.warn("[元数据] 行业常驻循环失败，10分钟后再试: {}", String.valueOf(t));
            }
            sleepQuiet(300_000);
        }
    }

    /** 单标的元数据（行情 + 行业合并视图），无快照返回 null */
    public StockMeta getMeta(String symbol) {
        Quote q = quotes.get(symbol);
        if (q == null) {
            return null;
        }
        return new StockMeta(symbol, q.name(), q.market(),
                industriesBySymbol.getOrDefault(symbol, "未分类"),
                q.totalCapYi(), q.floatCapYi(), q.pe(), q.pb(),
                q.turnover(), q.amountYi(), q.price(), q.date());
    }

    /** 全市场元数据快照（symbol 升序） */
    public Map<String, StockMeta> getSnapshot() {
        Map<String, StockMeta> snapshot = new TreeMap<>();
        for (Map.Entry<String, Quote> e : quotes.entrySet()) {
            String symbol = e.getKey();
            Quote q = e.getValue();
            snapshot.put(symbol, new StockMeta(symbol, q.name(), q.market(),
                    industriesBySymbol.getOrDefault(symbol, "未分类"),
                    q.totalCapYi(), q.floatCapYi(), q.pe(), q.pb(),
                    q.turnover(), q.amountYi(), q.price(), q.date()));
        }
        return snapshot;
    }

    /** 行业 -> 覆盖只数（行业下拉用） */
    public Map<String, Integer> getIndustries() {
        Map<String, Integer> counts = new TreeMap<>();
        for (String industry : industriesBySymbol.values()) {
            counts.merge(industry, 1, Integer::sum);
        }
        return counts;
    }

    public String getQuoteDate() {
        return quoteDate;
    }

    public boolean isRefreshing() {
        return quoteRefreshing.get() || industryRefreshing.get();
    }

    /**
     * 手动触发全量行情刷新（页面按钮发起，异步执行）。已在刷新中返回 false。
     */
    public boolean triggerRefreshAsync() {
        if (!quoteRefreshing.compareAndSet(false, true)) {
            return false;
        }
        Thread worker = new Thread(() -> {
            try {
                doRefreshQuotesLocked();
            } finally {
                quoteRefreshing.set(false);
            }
        }, "stock-quote-manual");
        worker.setDaemon(true);
        worker.start();
        return true;
    }

    /** 全量行情刷新（常驻循环入口）：内部 CAS 防与手动刷新并发 */
    private void doRefreshQuotes() {
        if (!quoteRefreshing.compareAndSet(false, true)) {
            return;
        }
        try {
            doRefreshQuotesLocked();
        } finally {
            quoteRefreshing.set(false);
        }
    }

    /** 全量行情刷新主体：按本地缓存标的分批抓腾讯 qt，成功后原子落盘（调用方需已持锁） */
    private void doRefreshQuotesLocked() {
        long t0 = System.currentTimeMillis();
        List<String> symbols = marketDataService.listCachedSymbols();
        if (symbols.isEmpty()) {
            log.info("[元数据] 行情刷新跳过：本地K线缓存目录为空（等待预热）");
            return;
        }
        LocalDate today = LocalDate.now();
        Map<String, Quote> fresh = new TreeMap<>();
        int failedBatches = 0;
        for (int i = 0; i < symbols.size(); i += BATCH) {
            List<String> batch = symbols.subList(i, Math.min(i + BATCH, symbols.size()));
            String query = batch.stream().map(this::toTencentCode)
                    .reduce((a, b) -> a + "," + b).orElse("");
            try {
                byte[] bytes = restClient.get().uri(QT_URL + query).retrieve().body(byte[].class);
                String text = new String(bytes == null ? new byte[0] : bytes,
                        Charset.forName("GBK"));
                Matcher m = QT_ENTRY.matcher(text);
                while (m.find()) {
                    String[] f = m.group(2).split("~", -1);
                    if (f.length < 47) {
                        continue; // 字段数不足：接口格式变化，跳过该条
                    }
                    String symbol = m.group(1).substring(2);
                    double totalCapYi = dbl(f, 45);
                    if (totalCapYi <= 0) {
                        continue; // 无市值视为停牌/无效
                    }
                    fresh.put(symbol, new Quote(
                            f[1], classifyMarket(m.group(1), symbol),
                            totalCapYi, dbl(f, 44), dbl(f, 39), dbl(f, 46),
                            dbl(f, 38), dbl(f, 37) / 10000, dbl(f, 3), today.toString()));
                }
            } catch (Exception e) {
                failedBatches++;
                log.warn("[元数据] 行情批次失败({}只): {}", batch.size(), e.getMessage());
            }
            sleepQuiet(requestDelayMs);
        }
        if (fresh.size() < MIN_QUOTE_STOCKS) {
            log.warn("[元数据] 行情终得 {} 只（<{}只疑似接口异常或字段缺失），失败{}批，放弃本轮更新",
                    fresh.size(), MIN_QUOTE_STOCKS, failedBatches);
            return;
        }
        quotes = Map.copyOf(fresh);
        quoteDate = today.toString();
        lastQuoteAt = System.currentTimeMillis();
        saveQuoteFile();
        log.info("[元数据] 行情快照完成: {} 只 / {} 批, 失败{}, 耗时{}ms, 已落盘",
                quotes.size(), (symbols.size() + BATCH - 1) / BATCH, failedBatches,
                System.currentTimeMillis() - t0);
    }

    /** 安全取数：越界/空白/解析失败一律返回 0 */
    private static double dbl(String[] f, int i) {
        if (i >= f.length || f[i].isBlank()) {
            return 0;
        }
        try {
            return Double.parseDouble(f[i]);
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    /** 腾讯代码前缀：5/6/9/11/13 开头为沪，其余为深 */
    private String toTencentCode(String symbol) {
        if (symbol.startsWith("5") || symbol.startsWith("6") || symbol.startsWith("9")
                || symbol.startsWith("11") || symbol.startsWith("13")) {
            return "sh" + symbol;
        }
        return "sz" + symbol;
    }

    /** 市场归属：科创板/创业板/ETF/沪主板/深主板 */
    private static String classifyMarket(String code, String symbol) {
        if (symbol.startsWith("688") || symbol.startsWith("689")) {
            return "科创板";
        }
        if (symbol.startsWith("300") || symbol.startsWith("301") || symbol.startsWith("302")) {
            return "创业板";
        }
        if (code.startsWith("sh")) {
            if (symbol.startsWith("51") || symbol.startsWith("56") || symbol.startsWith("58")) {
                return "ETF";
            }
            return "沪主板";
        }
        if (symbol.startsWith("15") || symbol.startsWith("16") || symbol.startsWith("18")) {
            return "ETF";
        }
        return "深主板";
    }

    /** 全量行业刷新：剔除 ETF 后逐只调板块接口，每 100 只检查点合并落盘 */
    private void doRefreshIndustries() {
        long t0 = System.currentTimeMillis();
        List<String> symbols = new ArrayList<>(quotes.keySet());
        symbols.removeIf(s -> "ETF".equals(quotes.get(s).market()));
        if (symbols.isEmpty()) {
            log.info("[元数据] 行业刷新跳过：行情快照为空（等待行情刷新）");
            return;
        }
        if (!industryRefreshing.compareAndSet(false, true)) {
            return;
        }
        try {
            lastIndustryAt = System.currentTimeMillis();
            saveIndustryFile();
            Map<String, String> fresh = new TreeMap<>();
            int ok = 0;
            int noIndustry = 0;
            int done = 0;
            for (String symbol : symbols) {
                try {
                    String industry = fetchIndustry(symbol);
                    if (industry == null) {
                        noIndustry++;
                    } else {
                        fresh.put(symbol, industry);
                        ok++;
                    }
                } catch (Exception e) {
                    noIndustry++; // 单只失败计入无行业，不影响整体
                }
                done++;
                if (done % CHECKPOINT == 0) {
                    Map<String, String> merged = new TreeMap<>(industriesBySymbol);
                    merged.putAll(fresh);
                    industriesBySymbol = Map.copyOf(merged);
                    saveIndustryFile();
                    log.info("[元数据] 行业进度 {}/{}, 成功{}, 无行业{}, 耗时{}s",
                            done, symbols.size(), ok, noIndustry,
                            (System.currentTimeMillis() - t0) / 1000);
                }
                sleepQuiet(requestDelayMs);
            }
            Map<String, String> merged = new TreeMap<>(industriesBySymbol);
            merged.putAll(fresh);
            industriesBySymbol = Map.copyOf(merged);
            industryDate = LocalDate.now().toString();
            lastIndustryAt = System.currentTimeMillis();
            saveIndustryFile();
            log.info("[元数据] 行业快照完成: 本轮成功{} / 无行业{} / 累计{}只 / {}行业, 耗时{}s, 已落盘",
                    ok, noIndustry, industriesBySymbol.size(), getIndustries().size(),
                    (System.currentTimeMillis() - t0) / 1000);
        } finally {
            industryRefreshing.set(false);
        }
    }

    /** 拉取单只股票所属行业板块名称（012xxx 行业板块），失败返回 null */
    private String fetchIndustry(String symbol) throws Exception {
        String market = symbol.startsWith("5") || symbol.startsWith("6") ? "sh" : "sz";
        String url = PLATE_URL
                .replace("{code}", market + symbol)
                .replace("{market}", market);
        String body = restClient.get().uri(url).retrieve().body(String.class);
        if (body == null || body.isBlank()) {
            return null;
        }
        JsonNode root = objectMapper.readTree(body);
        if (root.path("code").asInt() != 0 || !root.path("data").isArray()) {
            return null;
        }
        for (JsonNode n : root.get("data")) {
            String code = n.path("code").asText("");
            if (INDUSTRY_CODE.matcher(code).matches()) {
                return n.path("name").asText("");
            }
        }
        return null;
    }

    /** 行情快照落盘：data/stock-meta.json（原子写，临时文件 + move） */
    private void saveQuoteFile() {
        try {
            ObjectNode root = objectMapper.createObjectNode();
            root.put("date", quoteDate);
            root.put("count", quotes.size());
            root.put("lastRunAt", lastQuoteAt);
            ObjectNode stocks = root.putObject("stocks");
            quotes.forEach((symbol, q) -> {
                ObjectNode n = stocks.putObject(symbol);
                n.put("name", q.name());
                n.put("market", q.market());
                n.put("totalCapYi", round2(q.totalCapYi()));
                n.put("floatCapYi", round2(q.floatCapYi()));
                n.put("pe", round2(q.pe()));
                n.put("pb", round2(q.pb()));
                n.put("turnover", round2(q.turnover()));
                n.put("amountYi", round2(q.amountYi()));
                n.put("price", q.price());
                n.put("date", q.date());
            });
            writeAtomic(META_FILE, objectMapper.writeValueAsString(root));
        } catch (Exception e) {
            log.warn("[元数据] 行情快照落盘失败（内存数据可继续用）: {}", e.getMessage());
        }
    }

    /** 行业快照落盘：data/stock-industry.json（原子写） */
    private void saveIndustryFile() {
        try {
            ObjectNode root = objectMapper.createObjectNode();
            root.put("date", LocalDate.now().toString());
            root.put("count", industriesBySymbol.size());
            root.put("lastRunAt", lastIndustryAt);
            ObjectNode industries = root.putObject("industries");
            industriesBySymbol.forEach((symbol, industry) -> industries.put(symbol, industry));
            writeAtomic(INDUSTRY_FILE, objectMapper.writeValueAsString(root));
        } catch (Exception e) {
            log.warn("[元数据] 行业快照落盘失败（内存数据可继续用）: {}", e.getMessage());
        }
    }

    /** 原子落盘：先写 .tmp 再 move（优先 ATOMIC_MOVE，失败降级普通 move） */
    private static void writeAtomic(Path file, String content) throws Exception {
        Path tmp = file.resolveSibling(file.getFileName() + ".tmp");
        Files.writeString(tmp, content, StandardCharsets.UTF_8);
        try {
            Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    /** 重启恢复：读 data/stock-meta.json 重建行情快照 */
    private void loadQuoteFile() {
        try {
            if (!Files.exists(META_FILE)) {
                log.info("[元数据] 行情快照文件不存在，等待后台行情抓取");
                return;
            }
            JsonNode root = objectMapper.readTree(Files.readString(META_FILE, StandardCharsets.UTF_8));
            Map<String, Quote> loaded = new TreeMap<>();
            JsonNode stocks = root.get("stocks");
            if (stocks != null && stocks.isObject()) {
                stocks.fields().forEachRemaining(e -> {
                    JsonNode n = e.getValue();
                    loaded.put(e.getKey(), new Quote(
                            n.path("name").asText(""),
                            n.path("market").asText(""),
                            n.path("totalCapYi").asDouble(),
                            n.path("floatCapYi").asDouble(),
                            n.path("pe").asDouble(),
                            n.path("pb").asDouble(),
                            n.path("turnover").asDouble(),
                            n.path("amountYi").asDouble(),
                            n.path("price").asDouble(),
                            n.path("date").asText("")));
                });
            }
            if (!loaded.isEmpty()) {
                quotes = Map.copyOf(loaded);
                quoteDate = root.path("date").asText("");
                lastQuoteAt = root.path("lastRunAt").asLong(0);
                log.info("[元数据] 本地行情快照加载 {} 只 (快照日 {}, 上次运行 {})",
                        quotes.size(), quoteDate,
                        lastQuoteAt > 0 ? Instant.ofEpochMilli(lastQuoteAt) : "从未");
            }
        } catch (Exception e) {
            log.warn("[元数据] 本地行情快照加载失败，等待行情抓: {}", e.getMessage());
        }
    }

    /** 重启恢复：读 data/stock-industry.json 重建行业快照 */
    private void loadIndustryFile() {
        try {
            if (!Files.exists(INDUSTRY_FILE)) {
                log.info("[元数据] 行业快照文件不存在，等待后台行业抓取");
                return;
            }
            JsonNode root = objectMapper.readTree(Files.readString(INDUSTRY_FILE, StandardCharsets.UTF_8));
            Map<String, String> loaded = new TreeMap<>();
            JsonNode industries = root.get("industries");
            if (industries != null && industries.isObject()) {
                industries.fields().forEachRemaining(e ->
                        loaded.put(e.getKey(), e.getValue().asText()));
            }
            if (!loaded.isEmpty()) {
                industriesBySymbol = Map.copyOf(loaded);
                industryDate = root.path("date").asText("");
                lastIndustryAt = root.path("lastRunAt").asLong(0);
                log.info("[元数据] 本地行业快照加载 {} 只 / {} 行业 (上次运行 {})",
                        loaded.size(), getIndustries().size(),
                        lastIndustryAt > 0 ? Instant.ofEpochMilli(lastIndustryAt) : "从未");
            }
        } catch (Exception e) {
            log.warn("[元数据] 本地行业快照加载失败，等待行业抓: {}", e.getMessage());
        }
    }

    /** 保留两位小数 */
    private static double round2(double v) {
        return Math.round(v * 100) / 100.0;
    }

    /** 可中断的静默 sleep */
    private void sleepQuiet(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /** 数据目录：与运行时 class 位置对齐的项目 data/，失败兜底相对路径 */
    private static Path resolveDataDir() {
        try {
            Path base = Paths.get(StockMetaService.class.getProtectionDomain()
                    .getCodeSource().getLocation().toURI()).getParent().getParent();
            if (base != null && Files.isDirectory(base)) {
                return base.resolve("data");
            }
        } catch (Exception ignore) {
            // 兜底：相对路径 data
        }
        return Paths.get("data");
    }

    /** HTTP 工厂：连接超时 5s，读超时 10s */
    private static ClientHttpRequestFactory requestFactory() {
        HttpClient client = HttpClient.newBuilder()
                .connectTimeout(Duration.ofSeconds(5))
                .build();
        JdkClientHttpRequestFactory factory = new JdkClientHttpRequestFactory(client);
        factory.setReadTimeout(Duration.ofSeconds(10));
        return factory;
    }

    // ---------------------------------------------------------------- 模型

    /** 腾讯 qt 行情条目（原始字段，金额单位：亿元） */
    private record Quote(String name, String market,
                         double totalCapYi, double floatCapYi, double pe, double pb,
                         double turnover, double amountYi, double price, String date) {
    }

    /** 对外元数据（/api/meta）：行业取自板块快照，缺省"未分类" */
    public record StockMeta(String symbol, String name, String market, String industry,
                            double totalCapYi, double floatCapYi, double pe, double pb,
                            double turnover, double amountYi, double price, String date) {
    }
}
