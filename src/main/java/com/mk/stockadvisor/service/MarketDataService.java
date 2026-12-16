package com.mk.stockadvisor.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mk.stockadvisor.model.Candle;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClient;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.LocalDate;
import java.time.LocalTime;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 行情数据源：腾讯行情 + 文件缓存历史主体。
 * <p>
 * 架构：
 * 1. 历史 K 线持久化到 ~/.stock-advisor/kline-cache/{symbol}.json，拿到 5 年数据后长期复用；
 * 2. 每次仅拉最近 10 根做增量合并（轻量请求）；
 * 3. 增量时校验重叠日期价格，发现前复权基准漂移（分红除权重算）自动全量刷新；
 * 4. 全量走腾讯按日期区间分页（2段×约30个月，单段上限640根），拼满5年——
 *    只要长数据，低于门槛直接报错，不做短数据降级兜底；
 * 5. 增量失败时用文件缓存兜底（最多缺当日最新价，历史长度不变）。
 * <p>
 * 请求方式对齐手动脉径：HTTP/1.1 + 浏览器请求头（东财已对Java与curl层全面拦截，弃用）。
 */
@Slf4j
@Service
public class MarketDataService {

    private static final String TENCENT_RECENT_URL =
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,,,{count},qfq";
    private static final String TENCENT_RANGE_URL =
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,{start},{end},640,qfq";

    private static final int BARS = 1250;         // 全量：约60个月
    private static final int FULL_MONTHS = 60;    // 全量窗口：约60个月
    private static final int MIN_BARS = 1000;     // 老股票长数据门槛：低于此视为被截断污染
    private static final int MIN_VALID_BARS = 60; // 指标可用下限（MA60）：次新股按此门槛验收
    private static final int INCREMENTAL_BARS = 10; // 增量：最近10根
    private static final int NAME_BATCH = 50;     // 批量名称查询：每次携带代码数
    private static final java.util.regex.Pattern NAME_ENTRY_PATTERN =
            java.util.regex.Pattern.compile("v_s[hz](\\d{6})=\"([^\"]*)\"");
    private static final int MAX_RETRY = 3;
    private static final long MEMORY_TTL_MS = 60_000; // 内存缓存60秒
    private static final long PAGE_TTL_MS = 30 * 60_000; // 页面查询内存缓存30分钟

    // 缓存放在项目根目录 data/kline-cache：按classpath定位项目根（IDEA运行=target/classes的上级，
    // jar运行=jar所在目录的上级），不受进程工作目录影响
    private static final Path CACHE_DIR = resolveCacheDir();

    /** 全市场名称持久化：symbol -> 中文名，启动加载、定期落盘，重启不丢 */
    private static final Path NAMES_FILE = CACHE_DIR.getParent().resolve("stock-names.json");

    private static Path resolveCacheDir() {
        try {
            Path codeSource = Paths.get(MarketDataService.class
                    .getProtectionDomain().getCodeSource().getLocation().toURI());
            Path projectRoot = codeSource.getParent().getParent();
            if (projectRoot != null && Files.isDirectory(projectRoot)) {
                return projectRoot.resolve("data").resolve("kline-cache");
            }
        } catch (Exception ignored) {
            // 定位失败退回相对路径
        }
        return Paths.get("data", "kline-cache");
    }

    private final RestClient restClient = RestClient.builder()
            .requestFactory(requestFactory())
            .defaultHeader("User-Agent",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                    + " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
            .defaultHeader("Accept", "*/*")
            .defaultHeader("Accept-Language", "zh-CN,zh;q=0.9")
            .defaultHeader("Referer", "https://gu.qq.com/")
            .defaultHeader("Connection", "close")
            .build();
    private final ObjectMapper objectMapper = new ObjectMapper();

    private record CacheEntry(List<Candle> candles, long cachedAt) {}
    private final Map<String, CacheEntry> memoryCache = new java.util.concurrent.ConcurrentHashMap<>();
    private final Map<String, String> nameCache = new java.util.concurrent.ConcurrentHashMap<>();
    /** 全市场最新已知交易日（各股K线末根日期的最大值）：页面"缓存是否新鲜"的统一基准 */
    private final java.util.concurrent.atomic.AtomicReference<String> latestTradeDate =
            new java.util.concurrent.atomic.AtomicReference<>("");

    /** 全市场最新已知交易日（拉取数据时只增不减的水位） */
    public String getLatestTradeDate() { return latestTradeDate.get(); }

    /**
     * 数据目录（kline-cache的上级），扫描结果等派生数据也存放于此
     */
    public Path dataDir() {
        return CACHE_DIR.getParent();
    }

    // ---------------------------------------------------------------- 名称持久化
    private volatile boolean namesDirty = false;

    /** 启动时加载本地名称缓存（data/stock-names.json） */
    @jakarta.annotation.PostConstruct
    public void initNames() {
        try {
            if (Files.exists(NAMES_FILE)) {
                JsonNode root = objectMapper.readTree(Files.readString(NAMES_FILE, StandardCharsets.UTF_8));
                root.fields().forEachRemaining(e -> {
                    String name = e.getValue().asText();
                    if (!name.isBlank()) {
                        nameCache.put(e.getKey(), name);
                    }
                });
                log.info("[名称] 本地名称缓存加载 {} 条", nameCache.size());
            }
        } catch (Exception e) {
            log.warn("load stock names failed, cause: {}", e.getMessage());
        }
    }

    /** 有新增名称时标记；后台任务轮末/停机时统一落盘 */
    private void markNameLearned(String symbol, String name) {
        nameCache.put(symbol, name);
        namesDirty = true;
    }

    /** 名称缓存落盘（脏时才写；刷新轮末/预热结束/停机时调用） */
    public void flushNames() {
        if (!namesDirty) {
            return;
        }
        try {
            ObjectNode root = objectMapper.createObjectNode();
            nameCache.forEach(root::put);
            Path tmp = NAMES_FILE.resolveSibling("stock-names.json.tmp");
            Files.writeString(tmp, objectMapper.writeValueAsString(root), StandardCharsets.UTF_8);
            try {
                Files.move(tmp, NAMES_FILE, java.nio.file.StandardCopyOption.REPLACE_EXISTING,
                        java.nio.file.StandardCopyOption.ATOMIC_MOVE);
            } catch (java.nio.file.AtomicMoveNotSupportedException e) {
                Files.move(tmp, NAMES_FILE, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            }
            namesDirty = false;
            log.info("[名称] 名称缓存落盘 {} 条", nameCache.size());
        } catch (Exception e) {
            log.warn("save stock names failed, cause: {}", e.getMessage());
        }
    }

    @jakarta.annotation.PreDestroy
    public void flushNamesOnShutdown() {
        flushNames();
    }

    /**
     * 列出已缓存全部标的代码（按文件名）
     */
    public List<String> listCachedSymbols() {
        try {
            if (!Files.isDirectory(CACHE_DIR)) {
                return List.of();
            }
            List<String> symbols = new ArrayList<>();
            try (var stream = Files.list(CACHE_DIR)) {
                stream.map(p -> p.getFileName().toString())
                        .filter(n -> n.endsWith(".json"))
                        .map(n -> n.substring(0, n.length() - 5))
                        .filter(n -> n.matches("\\d{6}"))
                        .forEach(symbols::add);
            }
            symbols.sort(String::compareTo);
            return symbols;
        } catch (Exception e) {
            log.warn("list cached symbols failed, cause: {}", e.getMessage());
            return List.of();
        }
    }

    /**
     * 逐出内存缓存（全量扫描场景防止数千标的数据常驻内存）
     */
    public void evictMemoryCache(String symbol) {
        memoryCache.remove(symbol);
    }

    /**
     * 缓存文件路径（纯缓存扫描按mtime增量判断用）
     */
    public Path cacheFileOf(String symbol) {
        return cacheFile(symbol);
    }

    /**
     * 只读本地缓存文件，绝不外联（纯缓存扫描用；读内存会绕过mtime变更检测，故只读文件）
     */
    public List<Candle> readCacheOnly(String symbol) {
        List<Candle> cached = loadFromFile(symbol);
        return cached == null ? List.of() : cached;
    }

    /**
     * 内存名称缓存查询（不外联，名称索引兜底用）
     */
    public String getCachedName(String symbol) {
        return nameCache.getOrDefault(symbol, "");
    }

    /**
     * 页面专用名称获取：有缓存直接返回；WAF冷却中不再外联等待（名称非关键数据，
     * 缺省显示代码即可），页面查询绝不为名称卡住。后台任务仍用 {@link #fetchName}。
     */
    public String fetchNameFast(String symbol) {
        String cached = nameCache.get(symbol);
        if (cached != null) {
            return cached;
        }
        if (System.currentTimeMillis() < wafBlockedUntil.get()) {
            return ""; // 冷却中：宁可没名字也不让页面等90秒
        }
        return fetchName(symbol);
    }

    /**
     * WAF是否处于冷却期（页面首次外联前快速失败用）
     */
    public boolean isWafCoolingDown() {
        return System.currentTimeMillis() < wafBlockedUntil.get();
    }

    /**
     * 查询证券名称（腾讯行情接口，GBK编码）。内存缓存，失败返回空串。
     */
    public String fetchName(String symbol) {        String cached = nameCache.get(symbol);
        if (cached != null) {
            return cached;
        }
        try {
            String code = toTencentCode(symbol);
            log.info("[外联] 腾讯名称 {}", code);
            byte[] bytes = withWafGuard(() -> restClient.get()
                    .uri("https://qt.gtimg.cn/q=" + code)
                    .retrieve()
                    .body(byte[].class));
            String text = new String(bytes == null ? new byte[0] : bytes,
                    java.nio.charset.Charset.forName("GBK"));
            // 响应形如 v_sh510300="1~沪深300ETF华泰柏瑞~510300~..."，名称在~分隔的第2段
            int start = text.indexOf('"');
            int end = text.lastIndexOf('"');
            if (start >= 0 && end > start) {
                String[] parts = text.substring(start + 1, end).split("~");
                if (parts.length > 1 && !parts[1].isBlank()) {
                    markNameLearned(symbol, parts[1]);
                    return parts[1];
                }
            }
        } catch (Exception e) {
            log.warn("fetch name failed, symbol={}, cause: {}", symbol, e.getMessage());
        }
        return "";
    }

    /**
     * 批量查询证券名称（全市场代码枚举用，每次携带最多50个代码）。
     * 无效代码不会返回条目，据此可探测代码是否对应真实股票。GBK编码。
     */
    public Map<String, String> fetchNamesBatch(List<String> symbols) {
        Map<String, String> names = new LinkedHashMap<>();
        for (int from = 0; from < symbols.size(); from += NAME_BATCH) {
            List<String> part = symbols.subList(from, Math.min(from + NAME_BATCH, symbols.size()));
            String query = part.stream().map(this::toTencentCode)
                    .collect(java.util.stream.Collectors.joining(","));
            try {
                log.debug("[外联] 腾讯名称-批量 {} 只", part.size());
                byte[] bytes = withWafGuard(() -> restClient.get()
                        .uri("https://qt.gtimg.cn/q=" + query)
                        .retrieve()
                        .body(byte[].class));
                String text = new String(bytes == null ? new byte[0] : bytes,
                        java.nio.charset.Charset.forName("GBK"));
                java.util.regex.Matcher m = NAME_ENTRY_PATTERN.matcher(text);
                while (m.find()) {
                    String[] fields = m.group(2).split("~");
                    if (fields.length > 1 && !fields[1].isBlank()) {
                        String symbol = m.group(1);
                        names.put(symbol, fields[1]); // 返回给调用方（枚举清单）
                        markNameLearned(symbol, fields[1]); // 顺带学习入持久化缓存
                    }
                }
            } catch (Exception e) {
                log.warn("fetch names batch failed ({}~{}), cause: {}",
                        part.get(0), part.get(part.size() - 1), e.getMessage());
            }
            sleep(300); // 批间节流：枚举期约220个请求，防止连发触发WAF
        }
        return names;
    }

    /**
     * 预置名称缓存（全市场枚举一次性获得名称，后续查询免外联）
     */
    public void putName(String symbol, String name) {
        if (name != null && !name.isBlank()) {
            markNameLearned(symbol, name);
        }
    }

    /**
     * 页面查询专用：优先取实时价格，取不到才退回缓存。
     * 1. 每次查询先拉一次腾讯 qt 实时单股行情（轻量请求），用实时价刷新/拼接当日K线；
     *    qt 取不到（假日/停牌/失败/疑似除权）→ 原样使用缓存，绝不拼失真数据；
     * 2. 缓存落后多个交易日 → 先走 fetchDaily 增量链路补历史，再实时兜底当日；
     * 3. WAF冷却中：内存/文件缓存兜底（qt 单股仍轻试），全都没有才快速报错，绝不等90秒。
     */
    public List<Candle> fetchForPage(String symbol) {
        if (isWafCoolingDown()) {
            CacheEntry mem = memoryCache.get(symbol);
            if (mem != null) {
                return appendTodayFromQuote(symbol, mem.candles());
            }
            List<Candle> cached = loadFromFile(symbol);
            if (cached != null && cached.size() >= MIN_VALID_BARS) {
                return appendTodayFromQuote(symbol, cached);
            }
            // 首次外联撞上WAF冷却：快速失败让页面立刻提示，绝不等90秒
            throw new IllegalStateException("腾讯限流冷却中，请约90秒后重试: " + symbol);
        }
        List<Candle> cached = loadFromFile(symbol);
        if (cached != null && cached.size() >= MIN_VALID_BARS) {
            if (isUpToDate(cached)) {
                // 缓存已达最新交易日：仍先拉 qt 实时行情刷新当日（取不到则原样返回缓存）
                log.debug("[数据] {} 页面查询: 缓存新鲜({}根, 末根{}), 尝试qt实时刷新",
                        symbol, cached.size(), cached.get(cached.size() - 1).date());
                return appendTodayFromQuote(symbol, cached);
            }
            // 缓存落后：先走增量链路补齐历史，再实时兜底当日
            return appendTodayFromQuote(symbol, fetchDaily(symbol));
        }
        return appendTodayFromQuote(symbol, fetchDaily(symbol));
    }

    /**
     * 缓存是否新鲜：末根日期已达全市场最新交易日；若是当日，须收盘后（15:05）才认。
     */
    private boolean isUpToDate(List<Candle> candles) {
        String latest = latestTradeDate.get();
        if (latest == null || latest.isEmpty()) {
            return false;
        }
        String lastDate = candles.get(candles.size() - 1).date();
        if (lastDate.compareTo(latest) < 0) {
            return false;
        }
        if (lastDate.equals(LocalDate.now().toString())) {
            // 当日盘中K线还会变：收盘后才算新鲜
            return LocalTime.now().isAfter(LocalTime.of(15, 5));
        }
        return true;
    }

    /**
     * qt 实时行情兜底：页面查询时拉一次腾讯 qt 单股行情，优先以实时价刷新当日K线。
     * - 缓存末根已是当日 → 用实时行情覆盖末根（盘中现价/高低量持续变化）；
     * - 末根不是当日 → 校验通过（昨日收盘=缓存末根收盘，防止除权错拼）就追加一根当日K线；
     * 任何失败/不一致都原样返回缓存，绝不拼接失真数据。
     */
    private List<Candle> appendTodayFromQuote(String symbol, List<Candle> candles) {
        try {
            if (candles == null || candles.isEmpty()) {
                return candles;
            }
            String today = LocalDate.now().toString();
            boolean hasToday = today.equals(candles.get(candles.size() - 1).date());
            String code = toTencentCode(symbol);
            byte[] bytes = restClient.get()
                    .uri("https://qt.gtimg.cn/q=" + code)
                    .retrieve().body(byte[].class);
            String text = new String(bytes == null ? new byte[0] : bytes,
                    java.nio.charset.Charset.forName("GBK"));
            java.util.regex.Matcher m = NAME_ENTRY_PATTERN.matcher(text);
            if (!m.find() || m.group(2) == null) {
                return candles;
            }
            String[] f = m.group(2).split("~", -1);
            if (f.length < 37) {
                return candles;
            }
            String ts = f[30];
            if (ts == null || ts.length() < 8) {
                return candles;
            }
            String quoteDate = ts.substring(0, 4) + "-" + ts.substring(4, 6) + "-" + ts.substring(6, 8);
            if (!today.equals(quoteDate)) {
                return candles; // qt 最新行情不是今日（假日/停牌）：不拼
            }
            double prevClose = parseQuietly(f[4]);
            double open = parseQuietly(f[5]);
            double price = parseQuietly(f[3]);
            double high = parseQuietly(f[33]);
            double low = parseQuietly(f[34]);
            double volume = parseQuietly(f[36]);
            if (!(open > 0 && price > 0 && high > 0)) {
                return candles;
            }
            if (hasToday) {
                // 末根已是当日：用 qt 实时行情覆盖（刷新盘中现价/高低量）。
                // 除权保护：qt 昨收应等于上一交易日收盘；数据仅1根时无从校验，直接信 qt。
                if (candles.size() >= 2
                        && Math.abs(prevClose - candles.get(candles.size() - 2).close()) > 1e-6) {
                    log.info("[数据] {} qt昨收{}与上一交易日收盘{}不一致(疑似除权), 放弃实时刷新",
                            symbol, prevClose, candles.get(candles.size() - 2).close());
                    return candles;
                }
                List<Candle> refreshed = new ArrayList<>(candles);
                refreshed.set(refreshed.size() - 1, new Candle(today, open, price, high, low, volume));
                log.info("[数据] {} qt实时行情刷新当日K线 {} 收{}", symbol, today, price);
                return refreshed;
            }
            double lastClose = candles.get(candles.size() - 1).close();
            if (Math.abs(prevClose - lastClose) > 1e-6) {
                log.info("[数据] {} qt行情{}与缓存末根收盘价{}不一致(疑似除权), 放弃当日拼接",
                        symbol, prevClose, lastClose);
                return candles;
            }
            List<Candle> withToday = new ArrayList<>(candles);
            withToday.add(new Candle(today, open, price, high, low, volume));
            log.info("[数据] {} K线接口不新鲜, qt行情兜底拼接当日K线 {} 收{}",
                    symbol, today, price);
            return withToday;
        } catch (Exception e) {
            log.debug("[数据] {} qt行情兜底无效: {}", symbol, e.getMessage());
            return candles;
        }
    }

    /** 安全取数：空白/解析失败返回 0 */
    private static double parseQuietly(String s) {
        if (s == null || s.isBlank()) {
            return 0;
        }
        try {
            return Double.parseDouble(s);
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    /**
     * 拉取约60个月前复权日K线：文件缓存历史 + 增量刷新最新
     *
     * @param symbol 6位代码：股票(600519/000001/300750)或场内基金(510300/159915)
     */
    public List<Candle> fetchDaily(String symbol) {
        CacheEntry mem = memoryCache.get(symbol);
        if (mem != null && System.currentTimeMillis() - mem.cachedAt() < MEMORY_TTL_MS) {
            log.info("[数据] {} 命中内存缓存({}根)", symbol, mem.candles().size());
            return mem.candles();
        }

        List<Candle> cached = loadFromFile(symbol);
        List<Candle> result;
        // 增量条件：老股票须达长数据门槛；次新股（首根晚于全量窗口起点，即返回已是全部历史）60根即可
        boolean incremental = cached != null && cached.size() >= MIN_VALID_BARS
                && (cached.size() >= MIN_BARS || isYoungHistory(cached));
        if (incremental) {
            // 历史主体来自文件，仅增量拉最近10根
            result = refreshIncremental(symbol, cached);
        } else {
            // 无文件或文件数据不足（被污染的短数据）：全量链路，失败即报错，不降级
            log.info("[数据] {} 无有效缓存({}), 走全量拉取",
                    symbol, cached == null ? "无文件" : cached.size() + "根不足门槛");
            result = doFetchFull(symbol);
        }
        if (isCacheable(result)) {
            memoryCache.put(symbol, new CacheEntry(result, System.currentTimeMillis()));
            // 老股票达到长数据门槛，或次新股返回即全部历史，才落盘；且数据有变化才写文件
            boolean changed = cached == null || result.size() != cached.size()
                    || !result.equals(cached);
            if (changed) {
                saveToFile(symbol, result);
            }
        }
        // 全市场最新交易日水位：只增不减
        String lastDate = result.get(result.size() - 1).date();
        latestTradeDate.updateAndGet(cur -> lastDate.compareTo(cur) > 0 ? lastDate : cur);
        log.debug("[数据] {} 输出{}根({})", symbol, result.size(),
                incremental ? "文件缓存+增量" : "全量拉取");
        return result;
    }

    // ---------------------------------------------------------------- 增量刷新
    /**
     * 增量刷新：拉最近10根，与文件缓存合并。
     * 校验重叠历史日期（排除缓存最后一根，盘中其价格会变）的开/收盘价：
     * - 价格不一致 → 发生除权（前复权基准重算），全量刷新；
     * - 没有任何重叠日期（缓存太旧，间隔超过10个交易日）→ 无法校验复权基准，
     *   强制全量刷新，绝不盲目拼接（防止新旧基准混拼导致数据失真）。
     */
    private List<Candle> refreshIncremental(String symbol, List<Candle> cached) {
        try {
            List<Candle> recent = fetchRecentFromTencent(symbol, INCREMENTAL_BARS);
            if (recent == null || recent.isEmpty()) {
                throw new IllegalStateException("incremental fetch empty");
            }
            validateCandles(recent);

            // 重叠区（缓存尾部10根，排除最后1根当日）
            Map<String, double[]> overlap = new HashMap<>();
            for (int i = Math.max(0, cached.size() - INCREMENTAL_BARS - 1); i < cached.size() - 1; i++) {
                Candle c = cached.get(i);
                overlap.put(c.date(), new double[]{c.open(), c.close()});
            }
            boolean hasOverlap = false;
            for (Candle r : recent) {
                double[] old = overlap.get(r.date());
                if (old == null) {
                    continue;
                }
                hasOverlap = true;
                if (Math.abs(old[0] - r.open()) > 1e-6 || Math.abs(old[1] - r.close()) > 1e-6) {
                    log.info("adjustment detected (rebased prices), full refresh, symbol={}", symbol);
                    return doFetchFull(symbol); // 失败会抛异常，由外层catch回退缓存
                }
            }
            if (!hasOverlap) {
                // 缓存太旧，拉回的增量与缓存无重叠，复权基准无法校验：宁全量不拼接
                log.info("cache too old to verify adjustment basis, full refresh, symbol={}", symbol);
                return doFetchFull(symbol);
            }

            // 合并：缓存 + 增量（按日期去重，新数据覆盖旧数据）
            Map<String, Candle> merged = new LinkedHashMap<>();
            for (Candle c : cached) {
                merged.put(c.date(), c);
            }
            for (Candle r : recent) {
                merged.put(r.date(), r);
            }
            return new ArrayList<>(merged.values());
        } catch (Exception e) {
            log.warn("incremental refresh failed, fallback to file cache, symbol={}, cause: {}",
                    symbol, e.getMessage());
            return cached;
        }
    }

    // ---------------------------------------------------------------- 全量链路
    /**
     * 腾讯全量：按日期区间分2段（每段约30个月，单段上限640根），合并拼满5年。
     * 只要长数据（≥MIN_BARS，次新股按全部历史验收），失败直接抛异常，不做短数据降级。
     */
    private List<Candle> doFetchFull(String symbol) {
        String code = toTencentCode(symbol);
        java.time.LocalDate today = java.time.LocalDate.now();
        // 2段×30个月（每段约610根<单段上限640根），合计约60个月；比3段省1/3请求量
        String[][] segments = {
                {today.minusMonths(60).toString(), today.minusMonths(30).toString()},
                {today.minusMonths(30).toString(), today.toString()}
        };
        for (int attempt = 1; attempt <= MAX_RETRY; attempt++) {
            try {
                Map<String, Candle> merged = new java.util.TreeMap<>();
                for (String[] seg : segments) {
                    for (Candle c : fetchRangeFromTencent(code, seg[0], seg[1])) {
                        merged.put(c.date(), c);
                    }
                }
                List<Candle> candles = new ArrayList<>(merged.values());
                if (candles.size() > BARS) {
                    candles = candles.subList(candles.size() - BARS, candles.size());
                }
                if (!isCacheable(candles)) {
                    log.warn("tencent returned incomplete data ({} bars), symbol={}, attempt={}",
                            candles.size(), symbol, attempt);
                    continue;
                }
                validateCandles(candles);
                return candles;
            } catch (Exception e) {
                log.warn("tencent full fetch attempt {} failed, symbol={}, cause: {}",
                        attempt, symbol, e.getMessage());
            }
            if (attempt < MAX_RETRY) {
                sleep(1500L * attempt); // 递增退避：1.5s, 3s
            }
        }
        throw new IllegalStateException("腾讯获取5年K线失败(已重试" + MAX_RETRY + "次): " + symbol);
    }

    // ---------------------------------------------------------------- 文件缓存
    private Path cacheFile(String symbol) {
        return CACHE_DIR.resolve(symbol + ".json");
    }

    private List<Candle> loadFromFile(String symbol) {
        try {
            Path file = cacheFile(symbol);
            if (!Files.exists(file)) {
                return null;
            }
            String raw = Files.readString(file, StandardCharsets.UTF_8);
            // 容错剥离UTF-8 BOM（PowerShell等工具写入时可能带上，Jackson不接受）
            if (!raw.isEmpty() && raw.charAt(0) == '\uFEFF') {
                raw = raw.substring(1);
            }
            JsonNode bars = objectMapper.readTree(raw).path("bars");
            if (!bars.isArray() || bars.isEmpty()) {
                return null;
            }
            List<Candle> candles = new ArrayList<>(bars.size());
            for (JsonNode b : bars) {
                if (b.size() < 6) {
                    continue;
                }
                candles.add(new Candle(b.get(0).asText(),
                        b.get(1).asDouble(), b.get(2).asDouble(),
                        b.get(3).asDouble(), b.get(4).asDouble(),
                        b.get(5).asDouble()));
            }
            log.debug("kline file cache loaded, symbol={}, bars={}", symbol, candles.size());
            return candles;
        } catch (Exception e) {
            log.warn("load kline cache file failed, symbol={}, cause: {}", symbol, e.getMessage());
            return null;
        }
    }

    private void saveToFile(String symbol, List<Candle> candles) {
        try {
            Path file = cacheFile(symbol);
            Files.createDirectories(file.getParent());
            ObjectNode root = objectMapper.createObjectNode();
            root.put("symbol", symbol);
            root.put("savedAt", java.time.LocalDate.now().toString());
            ArrayNode bars = root.putArray("bars");
            for (Candle c : candles) {
                ArrayNode row = bars.addArray();
                row.add(c.date());
                row.add(c.open());
                row.add(c.close());
                row.add(c.high());
                row.add(c.low());
                row.add(c.volume());
            }
            // 原子写：先写临时文件再move——防止扫描/预热并发写时，页面读到半截JSON
            Path tmp = file.resolveSibling(symbol + ".json.tmp");
            Files.writeString(tmp, objectMapper.writeValueAsString(root), StandardCharsets.UTF_8);
            try {
                Files.move(tmp, file, java.nio.file.StandardCopyOption.REPLACE_EXISTING,
                        java.nio.file.StandardCopyOption.ATOMIC_MOVE);
            } catch (java.nio.file.AtomicMoveNotSupportedException e) {
                Files.move(tmp, file, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            }
        } catch (Exception e) {
            log.warn("save kline cache file failed, symbol={}, cause: {}", symbol, e.getMessage());
        }
    }

    // ---------------------------------------------------------------- 主源：腾讯
    /**
     * 腾讯最近N根（增量用）。格式: [日期, 开盘, 收盘, 最高, 最低, 成交量]
     */
    private List<Candle> fetchRecentFromTencent(String symbol, int count) {
        String code = toTencentCode(symbol);
        // 常驻刷新任务逐标的调用，明细日志降为debug避免刷屏（root=info时不输出）
        log.debug("[外联] 腾讯K线-增量 {} 最近{}根", code, count);
        String body = withWafGuard(() -> restClient.get()
                .uri(TENCENT_RECENT_URL, code, count)
                .retrieve()
                .body(String.class));
        return parseTencentKlines(body, code);
    }

    /**
     * 腾讯按日期区间拉取（全量分页用），单段上限640根。
     */
    private List<Candle> fetchRangeFromTencent(String code, String start, String end) {
        log.info("[外联] 腾讯K线-全量段 {} {}~{}", code, start, end);
        String body = withWafGuard(() -> restClient.get()
                .uri(TENCENT_RANGE_URL, code, start, end)
                .retrieve()
                .body(String.class));
        return parseTencentKlines(body, code);
    }

    private List<Candle> parseTencentKlines(String body, String code) {
        JsonNode node;
        try {
            node = objectMapper.readTree(body == null ? "{}" : body)
                    .path("data").path(code);
        } catch (Exception e) {
            throw new IllegalStateException("解析腾讯响应失败", e);
        }
        // 优先前复权，个别品种只有不复权数据
        JsonNode klines = node.path("qfqday");
        if (!klines.isArray() || klines.isEmpty()) {
            klines = node.path("day");
        }
        if (!klines.isArray() || klines.isEmpty()) {
            return List.of();
        }

        List<Candle> candles = new ArrayList<>(klines.size());
        for (JsonNode k : klines) {
            // 格式: [日期, 开盘, 收盘, 最高, 最低, 成交量]
            if (k.size() < 6) {
                continue;
            }
            try {
                candles.add(new Candle(
                        k.get(0).asText(),
                        Double.parseDouble(k.get(1).asText()),
                        Double.parseDouble(k.get(2).asText()),
                        Double.parseDouble(k.get(3).asText()),
                        Double.parseDouble(k.get(4).asText()),
                        Double.parseDouble(k.get(5).asText())));
            } catch (NumberFormatException ignored) {
                // 跳过异常行
            }
        }
        return candles;
    }

    // ---------------------------------------------------------------- helpers
    /**
     * 腾讯WAF拦截的全局冷却门：任一线程命中501 WAF页后，全部外联统一暂停90秒再恢复，
     * 避免被限流后仍高频重试导致封禁升级。
     */
    private static final long WAF_COOLDOWN_MS = 90_000;
    private final java.util.concurrent.atomic.AtomicLong wafBlockedUntil =
            new java.util.concurrent.atomic.AtomicLong(0);

    private <T> T withWafGuard(java.util.function.Supplier<T> call) {
        // 页面请求线程快速失败：绝不让用户请求挂等90秒冷却（后台任务线程照常等）
        if (isPageRequestThread() && isWafCoolingDown()) {
            throw new IllegalStateException("WAF cooldown, page thread fast-fail");
        }
        awaitWafCoolDown();
        try {
            return call.get();
        } catch (org.springframework.web.client.HttpStatusCodeException e) {
            if (e.getStatusCode().value() == 501) {
                String body = e.getResponseBodyAsString();
                if (body != null && body.contains("waf.tencent.com")) {
                    markWafBlocked();
                }
            }
            throw e;
        }
    }

    private void awaitWafCoolDown() {
        long wait = wafBlockedUntil.get() - System.currentTimeMillis();
        if (wait > 0) {
            sleep(wait);
        }
    }

    private void markWafBlocked() {
        wafBlockedUntil.accumulateAndGet(System.currentTimeMillis() + WAF_COOLDOWN_MS, Math::max);
        log.warn("[WAF] 腾讯WAF拦截(501)，全部外联暂停冷却 {} 秒后自动恢复", WAF_COOLDOWN_MS / 1000);
    }

    /** 页面请求线程（Tomcat http-nio-*）：等待类操作须快速失败而非挂等 */
    private static boolean isPageRequestThread() {
        return Thread.currentThread().getName().startsWith("http-nio-");
    }

    /**
     * 次新股判定：首根K线日期晚于全量窗口起点——说明该股上市晚于窗口，
     * 腾讯返回的数据就是它的全部历史，无需按MIN_BARS长数据门槛苛求。
     */
    private boolean isYoungHistory(List<Candle> candles) {
        if (candles.isEmpty()) {
            return false;
        }
        String windowStart = java.time.LocalDate.now().minusMonths(FULL_MONTHS + 1).toString();
        return candles.get(0).date().compareTo(windowStart) > 0;
    }

    /**
     * 数据可入库：老股票达到长数据门槛（防截断污染）；次新股按下限60根验收（保证MA60等指标可算）。
     */
    private boolean isCacheable(List<Candle> candles) {
        return candles.size() >= MIN_BARS
                || (candles.size() >= MIN_VALID_BARS && isYoungHistory(candles));
    }

    /**
     * K线数据完整性校验：日期唯一且升序、价格均为正、最高≥开/收、最低≤开/收。
     * 任何一项不合法直接抛异常——宁可报错，不展示失真数据。
     */
    private void validateCandles(List<Candle> candles) {
        String prev = null;
        for (Candle c : candles) {
            if (c.date() == null || prev != null && c.date().compareTo(prev) <= 0) {
                throw new IllegalStateException("K线日期乱序或重复: " + c.date());
            }
            if (c.open() <= 0 || c.close() <= 0 || c.high() <= 0 || c.low() <= 0) {
                throw new IllegalStateException("K线出现非正价格: " + c.date());
            }
            if (c.high() < Math.max(c.open(), c.close()) || c.low() > Math.min(c.open(), c.close())) {
                throw new IllegalStateException("K线高低价与开收价矛盾: " + c.date());
            }
            prev = c.date();
        }
    }

    private JdkClientHttpRequestFactory requestFactory() {
        // 强制HTTP/1.1：对齐浏览器/手动脉径，规避Java HttpClient默认HTTP/2的TLS指纹拦截
        java.net.http.HttpClient httpClient = java.net.http.HttpClient.newBuilder()
                .version(java.net.http.HttpClient.Version.HTTP_1_1)
                .connectTimeout(java.time.Duration.ofSeconds(5))
                .followRedirects(java.net.http.HttpClient.Redirect.NORMAL)
                .build();
        JdkClientHttpRequestFactory factory = new JdkClientHttpRequestFactory(httpClient);
        factory.setReadTimeout(java.time.Duration.ofSeconds(10));
        return factory;
    }

    /**
     * 腾讯代码：沪市(6/5开头)前缀sh，深市(0/3/1开头)前缀sz
     */
    private String toTencentCode(String symbol) {
        char first = symbol.charAt(0);
        boolean shanghai = first == '6' || first == '5';
        return (shanghai ? "sh" : "sz") + symbol;
    }

    private void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
