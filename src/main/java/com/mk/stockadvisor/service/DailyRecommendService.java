package com.mk.stockadvisor.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mk.stockadvisor.model.Candle;
import jakarta.annotation.PostConstruct;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.time.LocalDate;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 每日推荐：两套独立模型（与 testdata/final_model.py、final_model2.py 的公式完全一致）。
 * <p>
 * 模型1 回踩金叉：|close/MA20-1|<1% 且 MA10>MA20 且 MA5>MA20 且 DIF上穿DEA(金叉)；按R5综合排序Top2；
 * 模型2 底部放量：close/MA20-1 < -8% 且 当日量/前20日均量>2 且 DIF>DEA；按MACD柱排序Top2。
 * <p>
 * 统一过滤：ST 与股价>300 的股票不推荐。
 * 买卖点提醒：读 data/daily-holdings.json 里的持仓（买入日/买入价/模型），
 * 结合最新K线判断卖出日到期或止盈触发。持仓由页面"确认买入"写入。
 */
@Slf4j
@Service
public class DailyRecommendService {

    private final MarketDataService marketDataService;
    private final ObjectMapper mapper = new ObjectMapper();

    @Value("${daily.topk:2}")
    private int topk;

    private final AtomicBoolean running = new AtomicBoolean(false);
    private volatile Map<String, Object> cached = Map.of();
    private volatile String cachedDate = "";
    private volatile Map<String, String> nameIndex = Map.of();
    /** 历史日期推荐结果缓存：日期 → 结果（落盘，重启保留） */
    private final Map<String, Map<String, Object>> historyCache = new ConcurrentHashMap<>();
    private volatile String latestTradingDate = "";
    private volatile long latestTradeCheckAt = 0;
    private final AtomicBoolean prewarmRunning = new AtomicBoolean(false);
    private volatile String prewarmStatus = "";

    // 与 testdata/final_model.py 完全一致的结算口径
    private static final double SLIP = 0.001, COMM = 0.00025, COMM_MIN = 5.0, STAMP = 0.0005;

    public DailyRecommendService(MarketDataService marketDataService) {
        this.marketDataService = marketDataService;
        loadHistoryCache();
    }

    /**
     * 启动后自动补齐新增交易日：缓存最新日期落后于交易日历最新日期时，自动触发一次全量预热。
     * 这样每次重启服务都会把缓存跟到最新，避免新交易日（如预热后新到的日期）查不到。
     */
    @PostConstruct
    public void autoPrewarmOnStartup() {
        Thread t = new Thread(() -> {
            try {
                Thread.sleep(3000); // 等服务完全就绪、K线刷新线程启动后再检查
                List<String> cal = tradingCalendar();
                if (cal.isEmpty()) return;
                String calLatest = cal.get(cal.size() - 1);
                String cacheLatest = historyCache.isEmpty() ? "" : historyCache.keySet().stream().max(Comparator.naturalOrder()).orElse("");
                log.info("[每日推荐] 启动预热检查：交易日历最新={} 缓存最新={}", calLatest, cacheLatest);
                if (cacheLatest.compareTo(calLatest) < 0) {
                    log.info("[每日推荐] 缓存落后，自动预热...");
                    prewarmHistoryAsync();
                }
            } catch (InterruptedException ignored) {
            } catch (Exception e) {
                log.warn("[每日推荐] 启动预热检查失败", e);
            }
        }, "daily-auto-prewarm-check");
        t.setDaemon(true);
        t.start();
    }

    private Path cacheFile() { return marketDataService.dataDir().resolve("daily-recommend-cache.json"); }

    private void loadHistoryCache() {
        try {
            Path f = cacheFile();
            if (!Files.exists(f)) return;
            JsonNode root = mapper.readTree(Files.readString(f, StandardCharsets.UTF_8));
            root.fieldNames().forEachRemaining(k -> {
                try {
                    historyCache.put(k, mapper.convertValue(root.get(k),
                            new com.fasterxml.jackson.core.type.TypeReference<Map<String, Object>>() {}));
                } catch (Exception ignore) { }
            });
            log.info("[每日推荐] 载入历史缓存 {} 天", historyCache.size());
        } catch (Exception e) {
            log.warn("load history cache failed, cause={}", e.getMessage());
        }
    }

    private synchronized void saveHistoryCache() {
        try {
            ObjectNode root = mapper.createObjectNode();
            for (Map.Entry<String, Map<String, Object>> e : historyCache.entrySet()) {
                root.set(e.getKey(), mapper.valueToTree(e.getValue()));
            }
            Files.createDirectories(cacheFile().getParent());
            Files.writeString(cacheFile(), mapper.writerWithDefaultPrettyPrinter().writeValueAsString(root),
                    StandardCharsets.UTF_8);
        } catch (Exception e) {
            log.warn("save history cache failed, cause={}", e.getMessage());
        }
    }

    /** 名称索引：读 data/stock-list.json（含 ST 标识），文件变更时重载 */
    private void reloadNameIndex() {
        try {
            Path f = marketDataService.dataDir().resolve("stock-list.json");
            if (Files.exists(f)) {
                Map<String, String> idx = new LinkedHashMap<>();
                JsonNode root = mapper.readTree(Files.readString(f, StandardCharsets.UTF_8));
                for (JsonNode n : root) {
                    if (n.has("symbol")) {
                        idx.put(n.path("symbol").asText(), n.path("name").asText(""));
                    }
                }
                nameIndex = idx;
            }
        } catch (Exception e) {
            log.warn("load name index failed, cause={}", e.getMessage());
        }
    }

    /** ST / *ST / SST 等风险股统一排除 */
    private static boolean isSt(String name) {
        return name != null && name.toUpperCase().contains("ST");
    }

    public boolean isRunning() { return running.get(); }

    public boolean refreshAsync() {
        if (running.get()) {
            return false;
        }
        cached = Map.of(); // 清缓存强制重算
        Thread t = new Thread(this::compute, "daily-recommend");
        t.setDaemon(true);
        t.start();
        return true;
    }

    /** 供Controller直接调用：当天实时，缓存空则同步算一次 */
    public Map<String, Object> get() {
        if (!cached.isEmpty()) {
            return cached;
        }
        compute();
        return cached;
    }

    /** 当天实时计算（refreshAsync 走这里） */
    private void compute() {
        if (!running.compareAndSet(false, true)) {
            return;
        }
        try {
            cached = buildBody(null);
            cachedDate = cached.get("date").toString();
        } finally {
            running.set(false);
        }
    }

    /** 指定交易日：当天走实时，历史先查缓存、未命中再计算并落盘 */
    public Map<String, Object> getForDate(String date) {
        String latest = getLatestTradingDate();
        if (date == null || date.isBlank() || date.equals(latest)) {
            Map<String, Object> r = new LinkedHashMap<>(get());
            r.put("fromCache", false);
            return r;
        }
        Map<String, Object> hit = historyCache.get(date);
        if (hit != null) {
            Map<String, Object> r = new LinkedHashMap<>(hit);
            r.put("fromCache", true);
            if (r.get("sellAlerts") == null || ((List<?>) r.get("sellAlerts")).isEmpty()) {
                r.put("sellAlerts", buildSellAlerts(marketDataService.listCachedSymbols()));
            }
            return r;
        }
        Map<String, Object> body = buildBody(date);
        Map<String, Object> store = new LinkedHashMap<>(body);
        store.remove("fromCache");
        historyCache.put(date, store);
        saveHistoryCache();
        Map<String, Object> r = new LinkedHashMap<>(body);
        r.put("fromCache", false);
        return r;
    }

    /**
     * 可选交易日：交易日历（基准股完整K线日期）+ 历史缓存key 的并集，全部倒序。
     * 不能只依赖缓存快照——每天新增的交易日（如预热后新到的日期）不在缓存里，会漏掉。
     */
    public List<String> availableDates() {
        TreeSet<String> set = new TreeSet<>(historyCache.keySet());
        for (String d : tradingCalendar()) set.add(d); // 交易日历兜底，覆盖缓存之后的新交易日
        String latest = getLatestTradingDate();
        if (!latest.isEmpty()) set.add(latest);
        List<String> ds = new ArrayList<>(set);
        ds.sort(Comparator.reverseOrder());
        if (!ds.isEmpty()) return ds;
        // 兜底：交易日历也拿不到时，取最近21个
        for (String s : marketDataService.listCachedSymbols()) {
            List<Candle> ks = marketDataService.readCacheOnly(s);
            if (ks.size() >= 21) {
                List<String> out = new ArrayList<>();
                for (int i = ks.size() - 1; i >= ks.size() - 21; i--) out.add(ks.get(i).date());
                return out;
            }
        }
        return latest.isEmpty() ? List.of() : List.of(latest);
    }

    public boolean isPrewarmRunning() { return prewarmRunning.get(); }
    public String getPrewarmStatus() { return prewarmStatus; }

    /**
     * 历史推荐全量预热：一次性预加载全市场K线与指标，逐日算推荐后只落盘一次。
     * 这样页面查任何历史日期都是缓存命中，避免逐日重算+反复写盘导致的卡顿。
     */
    public boolean prewarmHistoryAsync() {
        if (!prewarmRunning.compareAndSet(false, true)) return false;
        Thread t = new Thread(this::prewarmHistory, "daily-prewarm");
        t.setDaemon(true);
        t.start();
        return true;
    }

    private void prewarmHistory() {
        long t0 = System.currentTimeMillis();
        try {
            prewarmStatus = "预加载全市场K线...";
            List<String> symbols = marketDataService.listCachedSymbols();
            List<Preloaded> pre = preloadAll(symbols);
            if (pre.isEmpty()) {
                prewarmStatus = "无可用K线数据";
                return;
            }
            // 交易日历：取全市场出现过的所有交易日（每个 pre 的 dates 并集）
            Set<String> daySet = new TreeSet<>();
            for (Preloaded p : pre) for (String d : p.dates) daySet.add(d);
            List<String> days = new ArrayList<>(daySet);
            int total = days.size();
            log.info("[每日推荐] 预热开始 共{}个交易日 预加载{}只", total, pre.size());

            int done = 0;
            for (String d : days) {
                Map<String, Object> picks = picksForDate(pre, d);
                Map<String, Object> body = new LinkedHashMap<>();
                body.put("date", d);
                body.put("generatedAt", java.time.LocalDateTime.now().toString().substring(0, 19));
                body.put("scanned", pre.size());
                body.put("model1", Map.of("name", "模型1·回踩金叉", "holdDays", 20,
                        "partialTp", 0.15, "picks", picks.getOrDefault("model1", List.of())));
                body.put("model2", Map.of("name", "模型2·底部放量", "holdDays", 30,
                        "partialTp", 0.0, "picks", picks.getOrDefault("model2", List.of())));
                body.put("sellAlerts", List.of()); // 卖出提醒是动态的，实时查询时再补
                historyCache.put(d, body);
                done++;
                if (done % 100 == 0) {
                    prewarmStatus = "已算 " + done + "/" + total + " 个交易日";
                }
            }
            prewarmStatus = "写盘中...";
            saveHistoryCache(); // 全部算完后只写一次盘
            long ms = System.currentTimeMillis() - t0;
            prewarmStatus = "完成 " + total + " 个交易日，耗时 " + (ms / 1000) + " 秒";
            log.info("[每日推荐] 预热完成 {}个交易日 耗时{}ms", total, ms);
        } catch (Exception e) {
            prewarmStatus = "预热失败: " + e.getMessage();
            log.warn("[每日推荐] 预热失败", e);
        } finally {
            prewarmRunning.set(false);
        }
    }

    private static final Pattern DATE_IN_BARS = Pattern.compile("\\[\"(\\d{4}-\\d{2}-\\d{2})\"");

    public String getLatestTradingDate() {
        long now = System.currentTimeMillis();
        if (now - latestTradeCheckAt < 30_000 && !latestTradingDate.isEmpty()) {
            return latestTradingDate; // 30秒内复用，避免每次请求扫全部文件
        }
        String[] best = { marketDataService.getLatestTradeDate() };
        // 不依赖单只基准股（可能停牌/未刷新）：扫全部缓存文件尾部的最后一根K线日期，取最大值。
        // 后缀读取（每个文件仅尾部 512 字节），比解析全文件快几个量级。
        Path dir = marketDataService.dataDir().resolve("kline-cache");
        try (var stream = Files.list(dir)) {
            stream.filter(p -> p.getFileName().toString().endsWith(".json")).forEach(p -> {
                try (RandomAccessFile raf = new RandomAccessFile(p.toFile(), "r")) {
                    long len = raf.length();
                    int n = (int) Math.min(512, len);
                    raf.seek(len - n);
                    byte[] buf = new byte[n];
                    raf.readFully(buf);
                    Matcher m = DATE_IN_BARS.matcher(new String(buf, StandardCharsets.UTF_8));
                    String local = "";
                    while (m.find()) if (m.group(1).compareTo(local) > 0) local = m.group(1);
                    if (!local.isEmpty() && local.compareTo(best[0]) > 0) best[0] = local;
                } catch (Exception ignore) { }
            });
        } catch (Exception ignore) { }
        if (best[0].compareTo(latestTradingDate) > 0) {
            latestTradingDate = best[0]; // 只增不减
        }
        latestTradeCheckAt = now;
        return latestTradingDate;
    }

    /** 核心计算：targetDate=null 表示最新交易日；否则定位到该日索引（指标仍用完整序列算到该日） */
    private Map<String, Object> buildBody(String targetDate) {
        long t0 = System.currentTimeMillis();
        reloadNameIndex();
        List<String> symbols = marketDataService.listCachedSymbols();
        List<Map<String, Object>> m1 = Collections.synchronizedList(new ArrayList<>());
        List<Map<String, Object>> m2 = Collections.synchronizedList(new ArrayList<>());
        // 全市场三因子矩阵（按 symbols 索引），用于与 Python rank_factor 一致的全市场横截面 z
        double[][] factors = new double[][]{
                new double[symbols.size()], new double[symbols.size()], new double[symbols.size()]};
        for (double[] f : factors) Arrays.fill(f, Double.NaN); // 无效股票不参与 z

        ExecutorService pool = Executors.newFixedThreadPool(4);
        try {
            List<Future<?>> fs = new ArrayList<>();
            for (int k = 0; k < symbols.size(); k++) {
                final int idx = k;
                final String sym = symbols.get(k);
                fs.add(pool.submit(() -> analyzeOne(sym, idx, m1, m2, targetDate, factors)));
            }
            for (Future<?> f : fs) {
                try { f.get(); } catch (Exception ignore) { }
            }
        } finally {
            pool.shutdown();
        }

        applyCrossSectionalR5(m1, factors);
        List<Map<String, Object>> r1 = topk(m1, "score");
        List<Map<String, Object>> r2 = topk(m2, "macd");
        String day = targetDate != null && !targetDate.isBlank() ? targetDate : latestDate(symbols);
        List<Map<String, Object>> sellAlerts = buildSellAlerts(symbols);

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("date", day);
        body.put("generatedAt", java.time.LocalDateTime.now().toString().substring(0, 19));
        body.put("scanned", symbols.size());
        body.put("model1", Map.of("name", "模型1·回踩金叉", "holdDays", 20,
                "partialTp", 0.15, "picks", r1));
        body.put("model2", Map.of("name", "模型2·底部放量", "holdDays", 30,
                "partialTp", 0.0, "picks", r2));
        body.put("sellAlerts", sellAlerts);
        log.info("[每日推荐] {} 完成 {}只 模型1 {} 模型2 {} 耗时{}ms",
                day, symbols.size(), r1.size(), r2.size(), System.currentTimeMillis() - t0);
        return body;
    }

    private void analyzeOne(String sym, int idx, List<Map<String, Object>> m1, List<Map<String, Object>> m2,
                            String targetDate, double[][] factors) {
        try {
            List<Candle> ks = marketDataService.readCacheOnly(sym);
            if (ks.size() < 60) return;
            int n = ks.size();
            double[] close = new double[n], vol = new double[n];
            for (int i = 0; i < n; i++) {
                close[i] = ks.get(i).close();
                vol[i] = ks.get(i).volume();
            }
            double[] ma5 = sma(close, 5);
            double[] ma10 = sma(close, 10);
            double[] ma20 = sma(close, 20);
            double[][] macd = macd(close);
            double[] dif = macd[0], dea = macd[1];
            int i = n - 1;
            if (targetDate != null && !targetDate.isBlank()) {
                i = -1;
                for (int j = n - 1; j >= 0; j--) {
                    if (ks.get(j).date().equals(targetDate)) { i = j; break; }
                }
                if (i < 0) return; // 该股当日无数据（未上市/停牌）
            }
            if (Double.isNaN(ma20[i]) || Double.isNaN(dif[i]) || Double.isNaN(dea[i])) return;

            double c = close[i];
            double pct = i >= 1 && close[i - 1] > 0 ? c / close[i - 1] - 1 : Double.NaN; // 当日涨跌幅
            // 全市场三因子（与 Python rank_factor('R5_综合') 口径一致）
            double mxAll = Math.max(Math.abs(ma5[i] - ma10[i]),
                    Math.max(Math.abs(ma10[i] - ma20[i]), Math.abs(ma5[i] - ma20[i])));
            factors[0][idx] = Math.abs(dif[i] - dea[i]) / c;
            factors[1][idx] = -mxAll / c;
            factors[2][idx] = -(c / ma20[i] - 1);
            String name = nameIndex.get(sym);
            if (name == null || name.isBlank()) {
                name = marketDataService.getCachedName(sym);
            }
            if (isSt(name)) return; // 排除 ST / *ST 等风险股（两套模型统一过滤）
            if (c > 300) return;    // 股价>300 不推荐（两套模型统一过滤）

            // 模型1：回踩MA20 (±1%) + MA10>MA20 + MA5>MA20 + MACD金叉(前一日dif<=dea)
            double bias = c / ma20[i] - 1;
            boolean golden = i >= 1 && dif[i - 1] <= dea[i - 1] && dif[i] > dea[i];
            if (Math.abs(bias) < 0.01 && ma10[i] > ma20[i] && ma5[i] > ma20[i] && golden) {
                Map<String, Object> p = base(sym, name, ks.get(i), c, ma20[i], dif[i] - dea[i], vol[i]);
                p.put("pct", pct);
                p.put("_idx", idx); // 指向全市场因子矩阵，score 在 buildBody 统一计算
                m1.add(p);
            }
            // 模型2：超跌<-8% + 量比>2(当日量/前20日均量) + DIF>DEA
            double sum20 = 0;
            boolean enough = i >= 20;
            if (enough) {
                for (int j = i - 20; j < i; j++) sum20 += vol[j];
            }
            double vr = enough && sum20 > 0 ? vol[i] / (sum20 / 20) : Double.NaN;
            if (bias < -0.08 && vr > 2.0 && dif[i] > dea[i]) {
                Map<String, Object> p = base(sym, name, ks.get(i), c, ma20[i], dif[i] - dea[i], vol[i]);
                p.put("pct", pct);
                p.put("vr", vr);
                m2.add(p);
            }
        } catch (Exception e) {
            log.warn("daily analyze failed {}, cause={}", sym, e.getMessage());
        }
    }

    private Map<String, Object> base(String sym, String name, Candle k, double c,
                                     double ma20, double macdHist, double vol) {
        Map<String, Object> p = new LinkedHashMap<>();
        p.put("symbol", sym);
        p.put("name", name);
        p.put("date", k.date());
        p.put("price", c);
        p.put("ma20Bias", c / ma20 - 1);
        p.put("macd", macdHist);
        p.put("volume", vol);
        return p;
    }

    /** 横截面 R5：全市场三因子各自标准化，再按候选索引求和（与 Python rank_factor('R5_综合') 一致） */
    private void applyCrossSectionalR5(List<Map<String, Object>> items, double[][] factors) {
        if (items.isEmpty()) return;
        double[] zh = zs(factors[0]), zsp = zs(factors[1]), zo = zs(factors[2]);
        for (Map<String, Object> p : items) {
            int idx = ((Number) p.get("_idx")).intValue();
            p.put("score", zh[idx] + zsp[idx] + zo[idx]);
        }
    }

    private double[] zs(double[] arr) {
        double m = 0; int cnt = 0;
        for (double v : arr) if (!Double.isNaN(v)) { m += v; cnt++; }
        if (cnt == 0) return new double[arr.length];
        m /= cnt;
        double s = 0;
        for (double v : arr) if (!Double.isNaN(v)) s += (v - m) * (v - m);
        s = Math.sqrt(s / cnt);
        double[] out = new double[arr.length];
        for (int i = 0; i < arr.length; i++)
            out[i] = Double.isNaN(arr[i]) ? Double.NaN : (arr[i] - m) / (s + 1e-9);
        return out;
    }

    private List<Map<String, Object>> topk(List<Map<String, Object>> src, String key) {
        List<Map<String, Object>> copy = new ArrayList<>(src);
        copy.sort((a, b) -> Double.compare(
                ((Number) b.get(key)).doubleValue(), ((Number) a.get(key)).doubleValue()));
        return copy.size() > topk ? new ArrayList<>(copy.subList(0, topk)) : copy;
    }

    private String latestDate(List<String> symbols) {
        String best = "";
        for (String s : symbols) {
            List<Candle> ks = marketDataService.readCacheOnly(s);
            if (!ks.isEmpty()) {
                String d = ks.get(ks.size() - 1).date();
                if (d.compareTo(best) > 0) best = d;
            }
        }
        return best;
    }

    /** 卖出净所得 = 股数×价×(1-滑点) - 佣金(最低5元) - 印花税(ETF免)，与回测 sell_proceeds 一致 */
    private double sellProceeds(double shares, double px, boolean isEtf) {
        double gross = shares * px * (1 - SLIP);
        double fee = Math.max(gross * COMM, COMM_MIN);
        double stamp = isEtf ? 0.0 : gross * STAMP;
        return gross - fee - stamp;
    }

    private static boolean isEtf(String sym) {
        return sym.startsWith("5") || sym.startsWith("1");
    }

    /** 买入股数：股价>50 买1手(100股)；否则按5000元预算向下取整到整手，至少1手。按含滑点买入价判断。 */
    private int sharesFor(double closePrice) {
        double entry = closePrice * (1 + SLIP);
        if (entry > 50) return 100;
        int s = (int) Math.floor(5000.0 / entry / 100.0) * 100;
        return Math.max(100, s);
    }

    /** 买入后首次触及+15%止盈价的K线索引；-1 表示尚未触及（回测口径：触及即卖半） */
    private int findPartialIndex(List<Candle> ks, int bi, double buyPrice, double tp) {
        if (tp <= 0) return -1;
        double target = buyPrice * (1 + tp);
        for (int i = bi; i < ks.size(); i++) {
            if (ks.get(i).high() >= target) return i;
        }
        return -1;
    }

    /** 交易日历（基准股 000001，几乎不停牌），用于卖出提醒窗口 */
    private List<String> tradingCalendar() {
        List<String> symbols = marketDataService.listCachedSymbols();
        for (int pass = 0; pass < 2; pass++) {
            for (String s : symbols) {
                if (pass == 0 && !s.equals("000001")) continue;
                List<Candle> ks = marketDataService.readCacheOnly(s);
                if (ks.size() >= 60) {
                    List<String> ds = new ArrayList<>();
                    for (Candle k : ks) ds.add(k.date());
                    return ds;
                }
            }
        }
        return List.of();
    }

    /** 卖出提醒：最近7个交易日已卖出（止盈卖半/持有到期清仓），带已实现盈亏 */
    private List<Map<String, Object>> buildSellAlerts(List<String> symbols) {
        List<Map<String, Object>> alerts = new ArrayList<>();
        List<String> cal = tradingCalendar();
        if (cal.isEmpty()) return alerts;
        int from = Math.max(0, cal.size() - 7);
        Set<String> recent = new TreeSet<>(cal.subList(from, cal.size()));

        for (Map<String, Object> h : getHoldings()) {
            String sym = h.get("symbol") == null ? "" : String.valueOf(h.get("symbol"));
            String name = h.get("name") == null ? "" : String.valueOf(h.get("name"));
            Object mo = h.get("model");
            int model = mo instanceof Number ? ((Number) mo).intValue() : 0;
            Object partialDate = h.get("partialDate");
            Object exitDate = h.get("exitDate");
            boolean closed = Boolean.TRUE.equals(h.get("closed"));
            if (partialDate != null && !"-".equals(partialDate) && recent.contains(partialDate.toString())) {
                Map<String, Object> a = new LinkedHashMap<>();
                a.put("symbol", sym); a.put("name", name); a.put("model", model);
                a.put("sellDate", partialDate.toString());
                a.put("action", "止盈卖半");
                a.put("price", h.get("partialPrice"));
                a.put("profit", h.get("partialProfit"));
                alerts.add(a);
            }
            if (closed && exitDate != null && recent.contains(exitDate.toString())) {
                Map<String, Object> a = new LinkedHashMap<>();
                a.put("symbol", sym); a.put("name", name); a.put("model", model);
                a.put("sellDate", exitDate.toString());
                a.put("action", h.get("tpFullExit") == Boolean.TRUE ? "止盈清仓" : "持有到期清仓");
                a.put("price", h.get("exitPrice"));
                a.put("profit", h.get("exitProfit"));
                alerts.add(a);
            }
        }
        alerts.sort((a, b) -> String.valueOf(b.get("sellDate")).compareTo(String.valueOf(a.get("sellDate"))));
        return alerts;
    }

    /** 写入/读取持仓（页面确认买入时调用） */
    public synchronized boolean addHolding(String symbol, String name, int model,
                                            String buyDate, double buyPrice) {
        Path f = marketDataService.dataDir().resolve("daily-holdings.json");
        try {
            Files.createDirectories(f.getParent());
            ArrayNode arr = Files.exists(f)
                    ? (ArrayNode) mapper.readTree(Files.readString(f, StandardCharsets.UTF_8))
                    : mapper.createArrayNode();
            for (JsonNode h : arr) {
                if (h.path("symbol").asText().equals(symbol)
                        && h.path("model").asInt() == model
                        && h.path("buyDate").asText().equals(buyDate)) {
                    return false; // 已存在
                }
            }
            ObjectNode o = arr.addObject();
            o.put("symbol", symbol);
            o.put("name", name);
            o.put("model", model);
            o.put("buyDate", buyDate);
            o.put("buyPrice", buyPrice);
            o.put("partialDone", false);
            Files.writeString(f, mapper.writerWithDefaultPrettyPrinter().writeValueAsString(arr),
                    StandardCharsets.UTF_8);
            cached = Map.of(); // 触发重算
            return true;
        } catch (Exception e) {
            log.warn("add holding failed, cause={}", e.getMessage());
            return false;
        }
    }

    /**
     * 按介入日期重建跟踪：清空旧持仓，再从介入日到最新交易日逐日生成双模型 Top2。
     * 切换介入日期会得到对应的完整跟踪列表（而非在原列表上追加）。
     */
    public Map<String, Object> batchAddHoldings(String fromDate) {
        Map<String, Object> res = new LinkedHashMap<>();
        String latest = getLatestTradingDate();
        if (fromDate == null || fromDate.isBlank()) {
            res.put("error", "请先选择介入日期");
            return res;
        }
        List<String> symbols = marketDataService.listCachedSymbols();
        List<String> base = null;
        for (String s : symbols) { // 优先 000001 作交易日历基准（几乎不停牌）
            if (!s.equals("000001")) continue;
            List<Candle> ks = marketDataService.readCacheOnly(s);
            if (ks.size() >= 60) {
                List<String> ds = new ArrayList<>();
                for (Candle k : ks) ds.add(k.date());
                base = ds;
                break;
            }
        }
        if (base == null) {
            for (String s : symbols) {
                List<Candle> ks = marketDataService.readCacheOnly(s);
                if (ks.size() >= 60) {
                    List<String> ds = new ArrayList<>();
                    for (Candle k : ks) ds.add(k.date());
                    base = ds;
                    break;
                }
            }
        }
        if (base == null) {
            res.put("error", "无可用行情数据");
            return res;
        }
        Set<String> daySet = new TreeSet<>();
        for (String d : base) {
            if (d.compareTo(fromDate) >= 0 && d.compareTo(latest) <= 0) daySet.add(d);
        }
        List<String> days = new ArrayList<>(daySet);
        Map<String, Integer> calIdx = new HashMap<>();
        for (int i = 0; i < base.size(); i++) calIdx.put(base.get(i), i);

        // 重建：清空旧持仓（备份），避免切换介入日期时旧记录残留导致结果不变
        Path holdingsFile = marketDataService.dataDir().resolve("daily-holdings.json");
        int removed = 0;
        if (Files.exists(holdingsFile)) {
            try {
                JsonNode old = mapper.readTree(Files.readString(holdingsFile, StandardCharsets.UTF_8));
                if (old.isArray() && old.size() > 0) {
                    Files.writeString(marketDataService.dataDir().resolve("daily-holdings.before-rebuild.json"),
                            mapper.writerWithDefaultPrettyPrinter().writeValueAsString(old), StandardCharsets.UTF_8);
                    removed = old.size();
                }
                Files.writeString(holdingsFile, "[]", StandardCharsets.UTF_8);
            } catch (Exception e) {
                log.warn("clear holdings for rebuild failed, cause={}", e.getMessage());
            }
        }
        res.put("removed", removed);

        // 与 Python 回测一致：同一模型同一股票在持有期内不重复买入
        // key = model|symbol，value = 持有到期日（交易日历索引）
        Map<String, Integer> heldUntil = new HashMap<>();

        // 一次性预加载全市场K线与指标（只读一次文件），后续逐日复用，避免每天重扫全市场
        long t0 = System.currentTimeMillis();
        List<Preloaded> pre = preloadAll(symbols);
        log.info("[每日推荐] 批量回填预加载 {}只 耗时{}ms", pre.size(), System.currentTimeMillis() - t0);

        int added = 0, skipped = 0, skippedHeld = 0, picks = 0;
        for (String d : days) {
            int gi = calIdx.get(d);
            heldUntil.entrySet().removeIf(e -> e.getValue() <= gi);
            Map<String, Object> body = picksForDate(pre, d);
            for (int model = 1; model <= 2; model++) {
                Object po = body.get("model" + model);
                if (!(po instanceof List<?> pl)) continue;
                for (Object o : pl) {
                    if (!(o instanceof Map<?, ?> p)) continue;
                    Object symO = p.get("symbol"), pxO = p.get("price");
                    if (symO == null || pxO == null) continue;
                    String sym = String.valueOf(symO);
                    picks++;
                    String key = model + "|" + sym;
                    if (heldUntil.containsKey(key)) { skippedHeld++; continue; }
                    Object nmO = p.get("name");
                    String nm = nmO == null ? "" : String.valueOf(nmO);
                    double px = ((Number) pxO).doubleValue();
                    if (addHolding(sym, nm, model, d, px)) {
                        added++;
                        heldUntil.put(key, gi + (model == 1 ? 20 : 30));
                    } else {
                        skipped++;
                    }
                }
            }
        }
        res.put("from", fromDate);
        res.put("to", latest);
        res.put("days", days.size());
        res.put("picks", picks);
        res.put("added", added);
        res.put("skipped", skipped);
        res.put("skippedHeld", skippedHeld);
        log.info("[每日推荐] 批量回填 {}~{} {}天 推荐{}笔 新增{} 已存在{} 持有中跳过{} 耗时{}ms",
                fromDate, latest, days.size(), picks, added, skipped, skippedHeld,
                System.currentTimeMillis() - t0);
        return res;
    }

    /** 预加载结构：每只股票的收盘/成交/指标序列，供历史逐日选股复用 */
    private static class Preloaded {
        String sym, name;
        String[] dates;
        double[] close, vol, ma5, ma10, ma20, dif, dea;
        Map<String, Integer> dateIdx = new HashMap<>();
    }

    private List<Preloaded> preloadAll(List<String> symbols) {
        reloadNameIndex();
        List<Preloaded> out = new ArrayList<>();
        for (String sym : symbols) {
            try {
                List<Candle> ks = marketDataService.readCacheOnly(sym);
                if (ks.size() < 60) continue;
                Preloaded p = new Preloaded();
                p.sym = sym;
                String name = nameIndex.get(sym);
                p.name = (name == null || name.isBlank()) ? marketDataService.getCachedName(sym) : name;
                int n = ks.size();
                p.dates = new String[n];
                p.close = new double[n];
                p.vol = new double[n];
                for (int i = 0; i < n; i++) {
                    p.dates[i] = ks.get(i).date();
                    p.close[i] = ks.get(i).close();
                    p.vol[i] = ks.get(i).volume();
                    p.dateIdx.put(p.dates[i], i);
                }
                p.ma5 = sma(p.close, 5);
                p.ma10 = sma(p.close, 10);
                p.ma20 = sma(p.close, 20);
                double[][] md = macd(p.close);
                p.dif = md[0]; p.dea = md[1];
                out.add(p);
            } catch (Exception ignore) { }
        }
        return out;
    }

    /** 用预加载数据对指定交易日做双模型选股（与 buildBody 信号口径完全一致） */
    private Map<String, Object> picksForDate(List<Preloaded> pre, String date) {
        List<Map<String, Object>> m1 = new ArrayList<>();
        List<Map<String, Object>> m2 = new ArrayList<>();
        double[][] factors = new double[][]{new double[pre.size()], new double[pre.size()], new double[pre.size()]};
        for (double[] f : factors) Arrays.fill(f, Double.NaN);
        for (int idx = 0; idx < pre.size(); idx++) {
            Preloaded p = pre.get(idx);
            Integer i = p.dateIdx.get(date);
            if (i == null) continue;
            if (Double.isNaN(p.ma20[i]) || Double.isNaN(p.dif[i]) || Double.isNaN(p.dea[i])) continue;
            if (isSt(p.name) || p.close[i] > 300) continue;
            double c = p.close[i];
            double mxAll = Math.max(Math.abs(p.ma5[i] - p.ma10[i]),
                    Math.max(Math.abs(p.ma10[i] - p.ma20[i]), Math.abs(p.ma5[i] - p.ma20[i])));
            factors[0][idx] = Math.abs(p.dif[i] - p.dea[i]) / c;
            factors[1][idx] = -mxAll / c;
            factors[2][idx] = -(c / p.ma20[i] - 1);
            double bias = c / p.ma20[i] - 1;
            double pct = i >= 1 && p.close[i - 1] > 0 ? c / p.close[i - 1] - 1 : Double.NaN;
            boolean golden = i >= 1 && p.dif[i - 1] <= p.dea[i - 1] && p.dif[i] > p.dea[i];
            if (Math.abs(bias) < 0.01 && p.ma10[i] > p.ma20[i] && p.ma5[i] > p.ma20[i] && golden) {
                Map<String, Object> q = new LinkedHashMap<>();
                q.put("symbol", p.sym); q.put("name", p.name); q.put("date", date);
                q.put("price", c); q.put("ma20Bias", bias); q.put("macd", p.dif[i] - p.dea[i]);
                q.put("volume", p.vol[i]); q.put("pct", pct); q.put("_idx", idx);
                m1.add(q);
            }
            double sum20 = 0;
            boolean enough = i >= 20;
            if (enough) for (int j = i - 20; j < i; j++) sum20 += p.vol[j];
            double vr = enough && sum20 > 0 ? p.vol[i] / (sum20 / 20) : Double.NaN;
            if (bias < -0.08 && vr > 2.0 && p.dif[i] > p.dea[i]) {
                Map<String, Object> q = new LinkedHashMap<>();
                q.put("symbol", p.sym); q.put("name", p.name); q.put("date", date);
                q.put("price", c); q.put("ma20Bias", bias); q.put("macd", p.dif[i] - p.dea[i]);
                q.put("volume", p.vol[i]); q.put("pct", pct); q.put("vr", vr);
                m2.add(q);
            }
        }
        applyCrossSectionalR5(m1, factors);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("model1", topk(m1, "score"));
        body.put("model2", topk(m2, "macd"));
        return body;
    }

    /** 删除一条跟踪持仓 */
    public synchronized boolean deleteHolding(String symbol, int model, String buyDate) {
        Path f = marketDataService.dataDir().resolve("daily-holdings.json");
        if (!Files.exists(f)) return false;
        try {
            ArrayNode arr = (ArrayNode) mapper.readTree(Files.readString(f, StandardCharsets.UTF_8));
            ArrayNode keep = mapper.createArrayNode();
            boolean removed = false;
            for (JsonNode h : arr) {
                if (h.path("symbol").asText().equals(symbol)
                        && h.path("model").asInt() == model
                        && h.path("buyDate").asText().equals(buyDate)) {
                    removed = true;
                } else {
                    keep.add(h);
                }
            }
            if (!removed) return false;
            Files.writeString(f, mapper.writerWithDefaultPrettyPrinter().writeValueAsString(keep),
                    StandardCharsets.UTF_8);
            return true;
        } catch (Exception e) {
            log.warn("delete holding failed, cause={}", e.getMessage());
            return false;
        }
    }

    /**
     * 持仓汇总：最大持仓金额 = 逐日把所有在持仓期内的笔按当日收盘市值相加后取峰值（与回测 daily_mv 同口径）。
     * 另返回当前合计成本，便于对比。
     */
    public Map<String, Object> getHoldingSummary() {
        Map<String, Object> res = new LinkedHashMap<>();
        List<Map<String, Object>> hs = getHoldings();
        double totalCost = 0;
        for (Map<String, Object> h : hs) {
            Object a = h.get("amount");
            if (a instanceof Number) totalCost += ((Number) a).doubleValue();
        }
        Map<String, Double> dailyMv = new TreeMap<>();
        Path f = marketDataService.dataDir().resolve("daily-holdings.json");
        if (Files.exists(f)) {
            try {
                JsonNode root = mapper.readTree(Files.readString(f, StandardCharsets.UTF_8));
                for (JsonNode h : root) {
                    String sym = h.path("symbol").asText();
                    String buyDate = h.path("buyDate").asText();
                    int model = h.path("model").asInt();
                    double closePrice = h.path("buyPrice").asDouble();
                    double shares = sharesFor(closePrice);
                    double entry = closePrice * (1 + SLIP);
                    int holdDays = model == 1 ? 20 : 30;
                    double tp = model == 1 ? 0.15 : 0;
                    List<Candle> ks = marketDataService.readCacheOnly(sym);
                    int bi = -1;
                    for (int i = 0; i < ks.size(); i++) {
                        if (ks.get(i).date().equals(buyDate)) { bi = i; break; }
                    }
                    if (bi < 0) continue;
                    int pIdx = findPartialIndex(ks, bi, entry, tp);
                    int lots = (int) Math.round(shares / 100.0);
                    boolean tpFullExit = tp > 0 && pIdx >= 0 && lots <= 1;
                    int endIdx = tpFullExit ? pIdx : Math.min(bi + holdDays, ks.size() - 1);
                    double remainShares = tp > 0 && pIdx >= 0 && !tpFullExit
                            ? shares - ((lots + 1) / 2) * 100.0 : shares;
                    for (int i = bi; i <= endIdx && i < ks.size(); i++) {
                        int d = i;
                        double sh = (tp > 0 && pIdx >= 0 && !tpFullExit && i >= pIdx) ? remainShares : shares;
                        String day = ks.get(d).date();
                        dailyMv.merge(day, sh * ks.get(d).close(), Double::sum);
                    }
                }
            } catch (Exception e) {
                log.warn("compute max holding value failed, cause={}", e.getMessage());
            }
        }
        double maxMv = 0;
        String maxDate = "";
        for (Map.Entry<String, Double> e : dailyMv.entrySet()) {
            if (e.getValue() > maxMv) { maxMv = e.getValue(); maxDate = e.getKey(); }
        }
        res.put("maxHoldingValue", Math.round(maxMv));
        res.put("maxHoldingDate", maxDate);
        res.put("totalCost", Math.round(totalCost));
        res.put("holdingCount", hs.size());
        return res;
    }

    public List<Map<String, Object>> getHoldings() {
        Path f = marketDataService.dataDir().resolve("daily-holdings.json");
        List<Map<String, Object>> out = new ArrayList<>();
        if (!Files.exists(f)) return out;
        try {
            JsonNode root = mapper.readTree(Files.readString(f, StandardCharsets.UTF_8));
            for (JsonNode h : root) {
                Map<String, Object> m = new LinkedHashMap<>();
                String sym = h.path("symbol").asText();
                int model = h.path("model").asInt();
                String buyDate = h.path("buyDate").asText();
                double closePrice = h.path("buyPrice").asDouble(); // 用户存的是信号日收盘价
                int holdDays = model == 1 ? 20 : 30;
                double tp = model == 1 ? 0.15 : 0;
                boolean etf = isEtf(sym);

                // 买入价=收盘×(1+滑点)；股数：股价>50买1手，否则≤5000按整手；成本=成交额+佣金
                double entry = closePrice * (1 + SLIP);
                double shares = sharesFor(closePrice);
                double amount = shares * entry;
                double cost = amount + Math.max(amount * COMM, COMM_MIN);
                double totalCost0 = cost;

                m.put("symbol", sym);
                m.put("name", h.path("name").asText(""));
                m.put("model", model);
                m.put("buyDate", buyDate);
                m.put("buyPrice", Math.round(entry * 1000) / 1000.0);
                m.put("amount", Math.round(amount));
                m.put("shares", shares);
                m.put("holdDays", holdDays);
                m.put("sellRule", model == 1
                        ? "持有20日清仓 · 涨15%卖半（仅1手则清仓）"
                        : "持有30日清仓（不止盈不止损）");

                List<Candle> ks = marketDataService.readCacheOnly(sym);
                int bi = -1;
                for (int i = 0; i < ks.size(); i++) {
                    if (ks.get(i).date().equals(buyDate)) { bi = i; break; }
                }
                if (!ks.isEmpty() && bi >= 0) {
                    int lastIdx = ks.size() - 1;
                    int held = lastIdx - bi;
                    double price = ks.get(lastIdx).close();
                    String priceDate = ks.get(lastIdx).date();
                    boolean closed = held >= holdDays;

                    // 止盈：首次触及 entry*(1+tp)。够2手按整手卖半，仅1手则整笔清仓
                    int pIdx = findPartialIndex(ks, bi, entry, tp);
                    double partialShares = 0, partialPrice = 0, partialProfit = 0;
                    String partialDate = "-";
                    boolean tpFullExit = false;
                    String tpExitDate = "";
                    double tpExitPx = 0;
                    if (tp > 0 && pIdx >= 0) {
                        int lots = (int) Math.round(shares / 100.0);
                        double tpPx = entry * (1 + tp);
                        if (lots <= 1) {
                            // 仅1手，无法减半 → 止盈日整笔清仓
                            tpFullExit = true;
                            tpExitDate = ks.get(pIdx).date();
                            tpExitPx = tpPx;
                        } else {
                            // 卖半数向上取整到整手：3手卖2手、5手卖3手
                            int sellLots = (lots + 1) / 2;
                            partialShares = sellLots * 100.0;
                            partialPrice = tpPx;
                            partialDate = ks.get(pIdx).date();
                            double frac = partialShares / shares;
                            partialProfit = sellProceeds(partialShares, partialPrice, etf) - cost * frac;
                            cost -= cost * frac;
                            shares -= partialShares;
                        }
                    }

                    // 剩余仓位：止盈整笔清仓 / 满持有期清仓 / 按最新收盘浮动估值
                    double remainProfit;
                    String exitDate, exitPriceLabel;
                    if (tpFullExit) {
                        closed = true;
                        remainProfit = sellProceeds(shares, tpExitPx, etf) - cost;
                        exitDate = tpExitDate;
                        exitPriceLabel = String.format("%.2f", tpExitPx);
                    } else if (closed) {
                        int exitIdx = bi + holdDays;
                        double exitPx = ks.get(exitIdx).close();
                        remainProfit = sellProceeds(shares, exitPx, etf) - cost;
                        exitDate = ks.get(exitIdx).date();
                        exitPriceLabel = String.format("%.2f", exitPx);
                    } else {
                        remainProfit = sellProceeds(shares, price, etf) - cost; // 浮动：按现价卖出估算
                        exitDate = "还需" + (holdDays - held) + "交易日";
                        exitPriceLabel = "-";
                    }
                    double totalProfit = partialProfit + remainProfit;

                    m.put("price", price);
                    m.put("priceDate", priceDate);
                    m.put("held", held);
                    m.put("remain", Math.max(0, holdDays - held));
                    m.put("closed", closed);
                    m.put("partialDone", pIdx >= 0 && !tpFullExit);
                    m.put("tpFullExit", tpFullExit);
                    m.put("partialDate", partialDate);
                    m.put("partialPrice", Math.round(partialPrice * 100) / 100.0);
                    m.put("partialProfit", Math.round(partialProfit));
                    m.put("exitDate", exitDate);
                    m.put("exitPrice", exitPriceLabel);
                    m.put("exitProfit", Math.round(remainProfit));
                    m.put("totalProfit", Math.round(totalProfit));
                    m.put("profitPct", totalCost0 > 0 ? totalProfit / totalCost0 : 0);
                    m.put("tradeType", tpFullExit ? "止盈清仓(仅1手)"
                            : closed ? (pIdx >= 0 ? "分批+持有" : "持有到期")
                            : (pIdx >= 0 ? "分批+持有中" : "持有中"));
                }
                out.add(m);
            }
        } catch (Exception ignore) { }
        return out;
    }

    // ---- 指标（与Python口径一致）----
    private double[] sma(double[] x, int p) {
        double[] out = new double[x.length];
        double sum = 0;
        for (int i = 0; i < x.length; i++) {
            sum += x[i];
            if (i >= p) sum -= x[i - p];
            out[i] = i >= p - 1 ? sum / p : Double.NaN;
        }
        return out;
    }

    /** MACD: DIF=EMA12-EMA26, DEA=DIF的9期EMA(k=0.2), Python用dea=dif*0.2+dea*0.8 */
    private double[][] macd(double[] x) {
        int n = x.length;
        double[] e12 = ema(x, 12), e26 = ema(x, 26);
        double[] dif = new double[n], dea = new double[n];
        Arrays.fill(dif, Double.NaN);
        Arrays.fill(dea, Double.NaN);
        if (n > 25) {
            for (int i = 25; i < n; i++) dif[i] = e12[i] - e26[i];
            dea[25] = dif[25];
            for (int i = 26; i < n; i++) dea[i] = dif[i] * 0.2 + dea[i - 1] * 0.8;
        }
        return new double[][]{dif, dea};
    }

    private double[] ema(double[] x, int span) {
        double k = 2.0 / (span + 1);
        double[] e = new double[x.length];
        e[0] = x[0];
        for (int i = 1; i < x.length; i++) e[i] = x[i] * k + e[i - 1] * (1 - k);
        return e;
    }
}
