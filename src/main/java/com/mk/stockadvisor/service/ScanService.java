package com.mk.stockadvisor.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mk.stockadvisor.model.Candle;
import com.mk.stockadvisor.model.Signal;
import com.mk.stockadvisor.model.StockAnalysis;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 全市场买点扫描器：手动触发、纯本地缓存（零外联）。
 * <p>
 * 1. 页面按钮手动触发，不挂定时任务；数据新鲜度由 CacheRefreshService 常驻增量刷新负责；
 * 2. 每标的只读本地K线缓存文件，并按文件mtime增量计算——K线没变的股票直接复用上轮
 *    三档结果，数千标的一轮扫描秒级完成，随时可点；
 * 3. 同一份K线按标准/宽松/关闭三档过滤各算一次，最新信号为买入即命中，一轮产出三份买点列表；
 * 4. 命中带买点质量等级（A超级/B比较/C一般，buyGrade；A级另需近5日均量放大≥前20日均量×1.4），
 *    供前端"超级建议"置顶排序；
 * 5. 名称只取本地来源（stock-list.json + 内存名称缓存），绝不外联；
 * 6. 结果按档位写 data/scan-result.json（重启保留），/api/scan 查询；
 * 7. 落后全市场最新交易日 maxStaleDays 个交易日以上的标的视为停牌/退市，命中剔除。
 */
@Slf4j
@Service
public class ScanService {

    private static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

    /** 一轮扫描同时产出三档结果（同一份K线，仅过滤口径不同） */
    private static final List<AnalysisService.FilterPreset> SCAN_MODES = List.of(
            AnalysisService.FilterPreset.STANDARD,
            AnalysisService.FilterPreset.LOOSE,
            AnalysisService.FilterPreset.OFF);

    private final MarketDataService marketDataService;
    private final AnalysisService analysisService;
    private final IndicatorService indicatorService;
    private final ObjectMapper objectMapper = new ObjectMapper();

    @Value("${scan.recent-bars:0}")
    private int recentBars;

    @Value("${scan.max-stale-days:0}")
    private int maxStaleDays;

    @Value("${scan.concurrency:4}")
    private int concurrency;

    private final AtomicBoolean running = new AtomicBoolean(false);
    private volatile Map<String, ScanResult> lastResults = Map.of();

    /** 单标的分析缓存：symbol -> (K线文件mtime, 最新交易日, 三档命中)；文件没变不重算 */
    private final Map<String, CachedAnalysis> analysisCache = new ConcurrentHashMap<>();

    /** 名称索引（本地 data/stock-list.json，变更时重载） */
    private volatile Map<String, String> nameIndex = Map.of();
    private volatile long nameIndexMtime = 0;

    public ScanService(MarketDataService marketDataService, AnalysisService analysisService,
                       IndicatorService indicatorService) {
        this.marketDataService = marketDataService;
        this.analysisService = analysisService;
        this.indicatorService = indicatorService;
    }

    /**
     * 手动触发扫描（页面按钮发起，异步执行）。已在扫描中返回 false。
     */
    public boolean triggerAsync() {
        if (running.get()) {
            return false;
        }
        Thread worker = new Thread(this::runScan, "scan-manual");
        worker.setDaemon(true);
        worker.start();
        return true;
    }

    public boolean isRunning() {
        return running.get();
    }

    private void runScan() {
        if (!running.compareAndSet(false, true)) {
            log.info("scan skipped: previous round still running");
            return;
        }
        try {
            doScan();
        } finally {
            running.set(false);
        }
    }

    private void doScan() {
        long t0 = System.currentTimeMillis();
        List<String> symbols = marketDataService.listCachedSymbols();
        if (symbols.isEmpty()) {
            log.info("scan: no cached symbols, skip");
            return;
        }
        reloadNameIndex();
        int conc = Math.max(1, concurrency);
        AtomicInteger recomputed = new AtomicInteger();

        /** symbol -> 最新缓存交易日（供停牌/退市剔除判定） */
        Map<String, String> staleIndex = new ConcurrentHashMap<>();

        Map<String, List<Hit>> hitsByMode = new LinkedHashMap<>();
        for (AnalysisService.FilterPreset p : SCAN_MODES) {
            hitsByMode.put(modeKey(p), new ArrayList<>());
        }
        ExecutorService pool = Executors.newFixedThreadPool(conc);
        try {
            List<Future<Map<String, List<Hit>>>> futures = new ArrayList<>(symbols.size());
            for (String symbol : symbols) {
                futures.add(pool.submit(() -> scanOne(symbol, recomputed, staleIndex)));
            }
            for (Future<Map<String, List<Hit>>> f : futures) {
                try {
                    f.get().forEach((mode, modeHits) -> hitsByMode.get(mode).addAll(modeHits));
                } catch (Exception e) {
                    // 单标的失败不影响整体
                }
            }
        } finally {
            pool.shutdown();
        }

        int staleDropped = filterStale(hitsByMode, staleIndex);

        String scannedAt = LocalDateTime.now().format(TS);
        Map<String, ScanResult> results = new LinkedHashMap<>();
        StringBuilder summary = new StringBuilder();
        for (AnalysisService.FilterPreset p : SCAN_MODES) {
            List<Hit> hits = hitsByMode.get(modeKey(p));
            hits.sort(Comparator.comparing(Hit::date).reversed()
                    .thenComparing(Hit::symbol));
            results.put(modeKey(p), new ScanResult(scannedAt, symbols.size(), hits));
            if (summary.length() > 0) {
                summary.append('/');
            }
            summary.append(modeKey(p)).append(' ').append(hits.size());
        }
        lastResults = results;
        saveResult(results);
        log.info("[扫描] 完成: {}只, 重算{}只(其余复用), 停牌/剔除{}只, 命中 [{}], 耗时{}ms",
                symbols.size(), recomputed.get(), staleDropped, summary, System.currentTimeMillis() - t0);
    }

    private String modeKey(AnalysisService.FilterPreset preset) {
        return preset.name().toLowerCase();
    }

    /** 持续放量：近5日均量 >= 之前20日均量×1.4（与页面/跟单统计同口径） */
    private static final int VOL_SHORT = 5;
    private static final int VOL_BASE = 20;
    private static final double VOL_SURGE_RATIO = 1.4;

    /**
     * 买点质量分档（与页面口径一致）：
     * A 超级 = 收盘>MA60 + MA20>=MA60多头排列 + RSI<65 未超买 + 近5日均量>=前20日均量×1.4；
     * B 比较 = 站上60日线 或 RSI<50 低位启动（原A级未放量降为B）；否则 C 一般。指标NaN按C处理。
     */
    private static boolean volumeSurge(double[] volume, int i) {
        if (volume == null || i < VOL_SHORT + VOL_BASE - 1 || i >= volume.length) {
            return false;
        }
        double sum5 = 0, sum20 = 0;
        for (int j = i - VOL_SHORT + 1; j <= i; j++) {
            sum5 += volume[j];
        }
        for (int j = i - VOL_SHORT - VOL_BASE + 1; j <= i - VOL_SHORT; j++) {
            sum20 += volume[j];
        }
        double avg5 = sum5 / VOL_SHORT, avg20 = sum20 / VOL_BASE;
        return avg20 > 0 && !Double.isNaN(avg5) && avg5 >= avg20 * VOL_SURGE_RATIO;
    }

    private static String buyGrade(double[] close, double[] ma20, double[] ma60,
                                   double[] rsi, double[] volume, int i) {
        if (i >= close.length || Double.isNaN(ma20[i]) || Double.isNaN(ma60[i]) || Double.isNaN(rsi[i])) {
            return "C";
        }
        double c = close[i];
        if (c > ma60[i] && ma20[i] >= ma60[i] && rsi[i] < 65 && volumeSurge(volume, i)) {
            return "A";
        }
        if (c > ma60[i] || rsi[i] < 50) {
            return "B";
        }
        return "C";
    }

    /**
     * 名称索引：stock-list.json 内容变更时重载（预热重新枚举会更新该文件）
     */
    private void reloadNameIndex() {
        try {
            Path file = marketDataService.dataDir().resolve("stock-list.json");
            if (Files.exists(file)) {
                long mtime = Files.getLastModifiedTime(file).toMillis();
                if (mtime != nameIndexMtime) {
                    Map<String, String> idx = new LinkedHashMap<>();
                    for (JsonNode n : objectMapper.readTree(Files.readString(file, StandardCharsets.UTF_8))) {
                        if (n.isObject() && n.has("symbol")) {
                            idx.put(n.path("symbol").asText(), n.path("name").asText(""));
                        }
                    }
                    nameIndex = idx;
                    nameIndexMtime = mtime;
                    log.info("[扫描] 名称索引加载 {} 条", idx.size());
                }
            }
        } catch (Exception e) {
            log.warn("load name index failed, cause: {}", e.getMessage());
        }
    }

    /**
     * 扫描单标的：按K线文件mtime增量——没变直接复用上轮三档结果；变了才重新读文件+三档分析
     */
    private Map<String, List<Hit>> scanOne(String symbol, AtomicInteger recomputed,
                                           Map<String, String> staleIndex) {
        try {
            Path file = marketDataService.cacheFileOf(symbol);
            if (!Files.exists(file)) {
                return Map.of();
            }
            long mtime = Files.getLastModifiedTime(file).toMillis();
            CachedAnalysis cached = analysisCache.get(symbol);
            if (cached != null && cached.mtime() == mtime) {
                staleIndex.put(symbol, cached.lastDate());
                return cached.hits(); // K线没变：复用
            }
            List<Candle> candles = marketDataService.readCacheOnly(symbol);
            if (candles.isEmpty()) {
                return Map.of();
            }
            recomputed.incrementAndGet();
            String lastDate = candles.get(candles.size() - 1).date();
            staleIndex.put(symbol, lastDate);

            double[] close = new double[candles.size()];
            double[] volume = new double[candles.size()];
            for (int i = 0; i < candles.size(); i++) {
                close[i] = candles.get(i).close();
                volume[i] = candles.get(i).volume();
            }
            double[] ma20 = indicatorService.sma(close, 20);
            double[] ma60 = indicatorService.sma(close, 60);
            double[] rsi = indicatorService.rsi(close, 14);

            Map<String, List<Hit>> hits = new LinkedHashMap<>();
            String name = null;
            for (AnalysisService.FilterPreset preset : SCAN_MODES) {
                StockAnalysis analysis = analysisService.analyze(symbol, "", candles, preset);
                if (analysis.signals().isEmpty()) {
                    continue;
                }
                List<Hit> modeHits = new ArrayList<>();
                // 1) 10个交易日窗口内所有 A 级买点都保留：后续出现新买点/卖点也不覆盖
                for (Signal s : analysis.signals()) {
                    if (!"BUY".equals(s.type())) {
                        continue;
                    }
                    int barsSince = (candles.size() - 1) - s.index();
                    if (recentBars > 0 && barsSince > recentBars) {
                        continue;
                    }
                    String grade = buyGrade(close, ma20, ma60, rsi, volume, s.index());
                    if (!"A".equals(grade)) {
                        continue;
                    }
                    if (name == null) {
                        name = lookupName(symbol);
                    }
                    modeHits.add(new Hit(symbol, name, s.date(), s.price(), s.reason(), barsSince, grade));
                }
                // 2) B/C 级维持原逻辑：仅当最新信号是 BUY 且在窗口内才命中
                Signal last = analysis.signals().get(analysis.signals().size() - 1);
                if ("BUY".equals(last.type())) {
                    int barsSince = (candles.size() - 1) - last.index();
                    if (recentBars <= 0 || barsSince <= recentBars) {
                        String grade = buyGrade(close, ma20, ma60, rsi, volume, last.index());
                        if (!"A".equals(grade)) { // A 级已在上面全部收录，避免重复
                            if (name == null) {
                                name = lookupName(symbol);
                            }
                            modeHits.add(new Hit(symbol, name, last.date(), last.price(),
                                    last.reason(), barsSince, grade));
                        }
                    }
                }
                if (!modeHits.isEmpty()) {
                    hits.put(modeKey(preset), List.copyOf(modeHits));
                }
            }
            if (!hits.isEmpty()) {
                log.info("[扫描] 命中买点 {} {} {}档 {} 条",
                        symbol, name, hits.keySet(),
                        hits.values().stream().mapToInt(List::size).sum());
            }
            Map<String, List<Hit>> safe = Map.copyOf(hits);
            analysisCache.put(symbol, new CachedAnalysis(mtime, lastDate, safe));
            return safe;
        } catch (Exception e) {
            log.warn("scan one failed, symbol={}, cause: {}", symbol, e.getMessage());
            return Map.of();
        }
    }

    /** 名称本地解析：stock-list.json → 内存名称缓存 → 空（不外联） */
    private String lookupName(String symbol) {
        String name = nameIndex.get(symbol);
        if (name != null && !name.isBlank()) {
            return name;
        }
        return marketDataService.getCachedName(symbol);
    }

    /**
     * 停牌/退市剔除：以全市场最新缓存交易日为基准交易日历，落后超过 maxStaleDays
     * 个交易日的标的命中剔除；找不到基准日历时按自然日（maxStaleDays*1.4 向上取整）兜底。
     */
    private int filterStale(Map<String, List<Hit>> hitsByMode, Map<String, String> staleIndex) {
        if (staleIndex.isEmpty() || maxStaleDays <= 0) {
            return 0;
        }
        String newest = staleIndex.values().stream().max(Comparator.naturalOrder()).orElse(null);
        if (newest == null) {
            return 0;
        }
        // 基准交易日历：取一只落在最新交易日的标的，用其缓存K线日期序列
        List<String> refDates = null;
        for (Map.Entry<String, String> e : staleIndex.entrySet()) {
            if (newest.equals(e.getValue())) {
                List<Candle> candles = marketDataService.readCacheOnly(e.getKey());
                if (!candles.isEmpty()) {
                    refDates = candles.stream().map(Candle::date).toList();
                    break;
                }
            }
        }
        Set<String> stale = new HashSet<>();
        if (refDates != null) {
            for (Map.Entry<String, String> e : staleIndex.entrySet()) {
                if (tradingLag(refDates, e.getValue()) > maxStaleDays) {
                    stale.add(e.getKey());
                }
            }
        } else {
            LocalDate cutoff = LocalDate.now().minusDays((long) Math.ceil(maxStaleDays * 1.4));
            for (Map.Entry<String, String> e : staleIndex.entrySet()) {
                try {
                    if (LocalDate.parse(e.getValue()).isBefore(cutoff)) {
                        stale.add(e.getKey());
                    }
                } catch (Exception ignore) {
                    // 日期解析失败不参与判定
                }
            }
        }
        if (stale.isEmpty()) {
            return 0;
        }
        hitsByMode.forEach((mode, hits) -> hits.removeIf(h -> stale.contains(h.symbol())));
        log.info("[扫描] 剔除停牌/退市 {} 只（落后全市场最新{}个交易日，基准{}），样例{}",
                stale.size(), maxStaleDays, newest, stale.stream().sorted().limit(10).toList());
        return stale.size();
    }

    /** date 在交易日历 dates（升序）中落后最后一天多少个交易日 */
    private int tradingLag(List<String> dates, String date) {
        int idx = Collections.binarySearch(dates, date);
        if (idx >= 0) {
            return dates.size() - 1 - idx;
        }
        int ins = -idx - 1;
        return dates.size() - ins;
    }

    /**
     * 查询最近一次扫描的三档结果（内存优先，重启后读文件；兼容旧版单档格式归入宽松档）
     */
    public Map<String, ScanResult> getResults() {
        if (!lastResults.isEmpty()) {
            return lastResults;
        }
        try {
            Path file = resultFile();
            if (Files.exists(file)) {
                JsonNode root = objectMapper.readTree(Files.readString(file, StandardCharsets.UTF_8));
                Map<String, ScanResult> results = new LinkedHashMap<>();
                if (root.has("hits")) { // 旧版单档格式
                    results.put("loose", objectMapper.treeToValue(root, ScanResult.class));
                } else {
                    for (AnalysisService.FilterPreset p : SCAN_MODES) {
                        JsonNode node = root.path(modeKey(p));
                        if (node.isObject()) {
                            results.put(modeKey(p), objectMapper.treeToValue(node, ScanResult.class));
                        }
                    }
                }
                return results;
            }
        } catch (Exception e) {
            log.warn("load scan result failed, cause: {}", e.getMessage());
        }
        return Map.of();
    }

    private Path resultFile() {
        return marketDataService.dataDir().resolve("scan-result.json");
    }

    private void saveResult(Map<String, ScanResult> results) {
        try {
            Path file = resultFile();
            Files.createDirectories(file.getParent());
            ObjectNode root = objectMapper.createObjectNode();
            results.forEach((mode, r) -> root.set(mode, objectMapper.valueToTree(r)));
            Files.writeString(file, objectMapper.writerWithDefaultPrettyPrinter()
                    .writeValueAsString(root), StandardCharsets.UTF_8);
        } catch (Exception e) {
            log.warn("save scan result failed, cause: {}", e.getMessage());
        }
    }

    // ---------------------------------------------------------------- 模型
    /** 单标的缓存：K线文件mtime + 最新交易日 + 三档命中结果 */
    private record CachedAnalysis(long mtime, String lastDate, Map<String, List<Hit>> hits) {
    }

    public record ScanResult(String scannedAt, int scanned, List<Hit> hits) {
    }

    public record Hit(String symbol, String name, String date, double price,
                      String reason, int barsSince, String grade) {
    }
}
