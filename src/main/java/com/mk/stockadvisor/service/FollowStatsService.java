package com.mk.stockadvisor.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.mk.stockadvisor.model.Candle;
import com.mk.stockadvisor.model.SignalStatsReport;
import jakarta.annotation.PostConstruct;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 全市场跟单统计（等份额跟单模拟，纯本地缓存，不外联）：
 * 对全部已缓存标的逐股复用 {@link SignalStatsService} 的 7 参重载口径
 * （每回合按卖出年份归属），按三档过滤模式（standard/loose/off）聚合：
 * - 回合级：总回合/胜回合/回合胜率/平均收益/盈亏比，并按买点等级 A/B/C 分组；
 * - 标的级：胜率、跑赢买入持有占比、平均策略收益 vs 平均持有收益；
 * - 分年级：各年策略收益、持有收益、胜率、跑赢率、回合胜率。
 * <p>
 * 结果落盘 data/follow-stats.json（启动时 @PostConstruct 重载，接口 getResult 直接返回），
 * 手动 POST /api/follow-stats/refresh 触发异步重算（compareAndSet 防重入）。
 */
@Slf4j
@Service
public class FollowStatsService {

    private static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

    /** 三档过滤口径（与扫描页一致，key 取枚举名小写） */
    private static final List<AnalysisService.FilterPreset> MODES = List.of(
            AnalysisService.FilterPreset.STANDARD,
            AnalysisService.FilterPreset.LOOSE,
            AnalysisService.FilterPreset.OFF);

    private final MarketDataService marketDataService;
    private final SignalStatsService signalStatsService;
    private final ObjectMapper objectMapper = new ObjectMapper();

    /** 每笔买入金额（元），与单股统计口径一致 */
    @Value("${follow.amount:10000}")
    private double amount;

    /** 止损幅度（%，0=关闭） */
    @Value("${follow.stop-pct:8}")
    private double stopPct;

    /** 统计并发线程数 */
    @Value("${follow.concurrency:8}")
    private int concurrency;

    private final AtomicBoolean running = new AtomicBoolean(false);

    private volatile Map<String, Object> result = Map.of();

    private static final Path RESULT_FILE = resolveDataDir().resolve("follow-stats.json");

    public FollowStatsService(MarketDataService marketDataService,
                              SignalStatsService signalStatsService) {
        this.marketDataService = marketDataService;
        this.signalStatsService = signalStatsService;
    }

    /**
     * 数据目录定位：代码/jar 所在位置上溯两级后的 data/ 目录
     * （target/classes -> 项目根 -> data），解析失败回落相对路径 data。
     */
    private static Path resolveDataDir() {
        try {
            Path codeSource = Paths.get(FollowStatsService.class.getProtectionDomain()
                    .getCodeSource().getLocation().toURI());
            Path dir = codeSource.getParent().getParent();
            if (dir != null && Files.isDirectory(dir)) {
                return dir.resolve("data");
            }
        } catch (Exception ignore) {
            // 回落到默认
        }
        return Paths.get("data");
    }

    /** 启动时重载上次落盘结果（有则恢复，无则保持空结果） */
    @PostConstruct
    public void start() {
        loadFromFile();
    }

    public boolean isRunning() {
        return running.get();
    }

    public Map<String, Object> getResult() {
        return result;
    }

    /** 手动触发异步统计（已在跑则返回 false） */
    public boolean triggerAsync() {
        if (!running.compareAndSet(false, true)) {
            return false;
        }
        Thread t = new Thread(this::runStats, "follow-stats-manual");
        t.setDaemon(true);
        t.start();
        return true;
    }

    /** 全量统计主流程：并发逐股计算 → 三档聚合 → 落盘；finally 兜底复位运行标记 */
    private void runStats() {
        long t0 = System.currentTimeMillis();
        try {
            List<String> symbols = marketDataService.listCachedSymbols();
            if (symbols.isEmpty()) {
                log.info("[跟单统计] 无缓存数据，跳过");
                return;
            }
            int threads = Math.max(1, concurrency);
            Map<String, ModeAgg> agg = new LinkedHashMap<>();
            for (AnalysisService.FilterPreset mode : MODES) {
                agg.put(mode.name().toLowerCase(), new ModeAgg());
            }
            AtomicInteger failed = new AtomicInteger(0);
            ExecutorService pool = Executors.newFixedThreadPool(threads);
            try {
                List<Future<StockOutcome>> futures = new ArrayList<>(symbols.size());
                for (String symbol : symbols) {
                    futures.add(pool.submit(() -> computeOne(symbol, failed)));
                }
                for (Future<StockOutcome> future : futures) {
                    try {
                        StockOutcome outcome = future.get();
                        if (outcome == null) {
                            continue;
                        }
                        for (Map.Entry<String, StockModeResult> e : outcome.modes.entrySet()) {
                            ModeAgg m = agg.get(e.getKey());
                            StockModeResult r = e.getValue();
                            for (Yearly y : r.yearly().values()) {
                                m.rounds.addAll(y.rounds);
                            }
                            m.strategyPcts.add(r.strategyPct());
                            m.buyHoldPcts.add(r.buyHoldPct());
                            m.mergeYearly(r.yearly());
                        }
                    } catch (Exception ex) {
                        failed.incrementAndGet();
                    }
                }
            } finally {
                pool.shutdown();
            }
            String date = LocalDate.now().toString();
            String scannedAt = LocalDateTime.now().format(TS);
            Map<String, Object> data = new LinkedHashMap<>();
            data.put("date", date);
            data.put("scannedAt", scannedAt);
            data.put("stocks", symbols.size());
            data.put("failed", failed.get());
            data.put("amount", amount);
            data.put("stopPct", stopPct);
            Map<String, Object> modes = new LinkedHashMap<>();
            for (AnalysisService.FilterPreset mode : MODES) {
                modes.put(mode.name().toLowerCase(),
                        agg.get(mode.name().toLowerCase()).toMap());
            }
            data.put("modes", modes);
            result = data;
            saveToFile();
            log.info("[跟单统计] 完成: {}只, 失败{}, 耗时{}ms, 已落盘",
                    symbols.size(), failed.get(), System.currentTimeMillis() - t0);
        } finally {
            running.set(false);
        }
    }

    /** 单标的计算：三档各跑一遍 7 参重载统计，任何异常只计失败不中断整轮 */
    private StockOutcome computeOne(String symbol, AtomicInteger failed) {
        try {
            List<Candle> candles = marketDataService.readCacheOnly(symbol);
            if (candles.size() < 60) {
                return null;
            }
            String name = marketDataService.getCachedName(symbol);
            StockOutcome outcome = new StockOutcome();
            for (AnalysisService.FilterPreset mode : MODES) {
                SignalStatsReport report = signalStatsService.stats(
                        symbol, name, candles, mode, amount, stopPct, null);
                outcome.modes.put(mode.name().toLowerCase(),
                        new StockModeResult(yearlyOf(report),
                                report.strategyPct(), report.buyHoldPct()));
            }
            return outcome;
        } catch (Exception e) {
            failed.incrementAndGet();
            return null;
        }
    }

    /**
     * 报告 → 分年归属：回合按卖出年份归档（RoundP）；同时用 dates/closes/equityCurve
     * 计算每年策略收益增量（净值曲线为百分比口径，首年基线0）与持有收益
     * （上年末收盘 → 本年末收盘，首年用本年首个收盘）。
     */
    private static Map<String, Yearly> yearlyOf(SignalStatsReport report) {
        List<String> dates = report.dates();
        List<Double> equityCurve = report.equityCurve();
        List<Double> closes = report.closes();
        Map<String, Yearly> byYear = new TreeMap<>();
        for (SignalStatsReport.RoundTrip t : report.trades()) {
            String year = t.sellDate().length() >= 4 ? t.sellDate().substring(0, 4) : "";
            if (!year.isBlank()) {
                byYear.computeIfAbsent(year, k -> new Yearly()).rounds
                        .add(new RoundP(t.retPct(), t.grade()));
            }
        }
        Map<String, int[]> yearIdx = new TreeMap<>();
        for (int i = 0; i < dates.size(); i++) {
            int idx = i;
            int[] range = yearIdx.computeIfAbsent(dates.get(i).substring(0, 4),
                    k -> new int[]{idx, idx});
            range[1] = i;
        }
        String prevYear = null;
        for (Map.Entry<String, int[]> e : yearIdx.entrySet()) {
            String year = e.getKey();
            int lastIdx = e.getValue()[1];
            Yearly y = byYear.computeIfAbsent(year, k -> new Yearly());
            double eqStart = 0;
            if (prevYear != null && yearIdx.containsKey(prevYear)) {
                eqStart = equityCurve.get(yearIdx.get(prevYear)[1]);
            }
            y.strategyDelta = round(equityCurve.get(lastIdx) - eqStart, 2);
            double closeEnd = closes.get(lastIdx);
            double prevClose = (prevYear != null && yearIdx.containsKey(prevYear))
                    ? closes.get(yearIdx.get(prevYear)[1])
                    : closes.get(e.getValue()[0]);
            y.holdPct = round((closeEnd / prevClose - 1) * 100, 2);
            prevYear = year;
        }
        return byYear;
    }

    private static double round(double v, int scale) {
        double p = Math.pow(10.0, scale);
        return Math.round(v * p) / p;
    }

    /** 结果落盘：先写临时文件再原子改名（失败降级普通改名；整体失败仅告警，内存结果仍可用） */
    private void saveToFile() {
        try {
            ObjectNode root = objectMapper.createObjectNode();
            root.putPOJO("data", result);
            Path tmp = RESULT_FILE.resolveSibling("follow-stats.json.tmp");
            Files.writeString(tmp, objectMapper.writeValueAsString(root), StandardCharsets.UTF_8);
            try {
                Files.move(tmp, RESULT_FILE,
                        StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
            } catch (AtomicMoveNotSupportedException e) {
                Files.move(tmp, RESULT_FILE, StandardCopyOption.REPLACE_EXISTING);
            }
        } catch (Exception e) {
            log.warn("[跟单统计] 落盘失败，内存结果可用: {}", e.getMessage());
        }
    }

    /** 启动重载：data/follow-stats.json 存在则恢复 data 节并打摘要日志 */
    private void loadFromFile() {
        try {
            if (!Files.exists(RESULT_FILE)) {
                return;
            }
            JsonNode root = objectMapper.readTree(Files.readString(RESULT_FILE, StandardCharsets.UTF_8));
            if (root.has("data")) {
                result = objectMapper.convertValue(root.get("data"), Map.class);
                log.info("[跟单统计] 重载上次结果: {}只 ({}), 模式{}",
                        result.getOrDefault("stocks", "?"),
                        result.getOrDefault("scannedAt", "?"),
                        ((Map) result.getOrDefault("modes", Map.of())).size());
            }
        } catch (Exception e) {
            log.warn("[跟单统计] 重载上次结果失败: {}", e.getMessage());
        }
    }

    // ---------------------------------------------------------------- 内部聚合类型

    /** 跟单回合（百分比收益 + 买点等级） */
    private record RoundP(double ret, String grade) {
    }

    /** 单标的单档结果：分年明细 + 整段策略/持有收益 */
    private record StockModeResult(Map<String, Yearly> yearly, double strategyPct, double buyHoldPct) {
    }

    /** 单标的结果（三档） */
    private static class StockOutcome {
        final Map<String, StockModeResult> modes = new LinkedHashMap<>();
    }

    /** 单标的单年的回合列表与年度收益指标 */
    private static class Yearly {
        final List<RoundP> rounds = new ArrayList<>();
        double strategyDelta;
        double holdPct;
    }

    /** 等级分组聚合（A/B/C 回合统计） */
    private static class GradeAgg {
        int rounds;
        int winRounds;
        double pctSum;

        void add(RoundP r) {
            rounds++;
            if (r.ret() > 0) {
                winRounds++;
            }
            pctSum += r.ret();
        }

        Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("rounds", rounds);
            m.put("winRounds", winRounds);
            m.put("roundWinRate", rounds > 0 ? round(winRounds * 100.0 / rounds, 2) : 0);
            m.put("avgRoundPct", rounds > 0 ? round(pctSum / rounds, 2) : 0);
            return m;
        }
    }

    /** 分年聚合（跨标的） */
    private static class YearAgg {
        int stocks;
        int winStocks;
        int beatStocks;
        double strategySum;
        double holdSum;
        int rounds;
        int winRounds;

        void add(Yearly y) {
            stocks++;
            if (y.strategyDelta > 0) {
                winStocks++;
            }
            if (y.strategyDelta > y.holdPct) {
                beatStocks++;
            }
            strategySum += y.strategyDelta;
            holdSum += y.holdPct;
            for (RoundP r : y.rounds) {
                rounds++;
                if (r.ret() > 0) {
                    winRounds++;
                }
            }
        }

        Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("stocks", stocks);
            m.put("avgStrategyPct", stocks > 0 ? round(strategySum / stocks, 2) : 0);
            m.put("avgBuyHoldPct", stocks > 0 ? round(holdSum / stocks, 2) : 0);
            m.put("stockWinRate", stocks > 0 ? round(winStocks * 100.0 / stocks, 2) : 0);
            m.put("beatHoldRate", stocks > 0 ? round(beatStocks * 100.0 / stocks, 2) : 0);
            m.put("rounds", rounds);
            m.put("roundWinRate", rounds > 0 ? round(winRounds * 100.0 / rounds, 2) : 0);
            return m;
        }
    }

    /** 单档全市场聚合 */
    private static class ModeAgg {
        final List<RoundP> rounds = new ArrayList<>();
        final List<Double> strategyPcts = new ArrayList<>();
        final List<Double> buyHoldPcts = new ArrayList<>();
        final Map<String, YearAgg> years = new TreeMap<>();

        void mergeYearly(Map<String, Yearly> yearly) {
            for (Map.Entry<String, Yearly> e : yearly.entrySet()) {
                years.computeIfAbsent(e.getKey(), k -> new YearAgg()).add(e.getValue());
            }
        }

        Map<String, Object> toMap() {
            int n = rounds.size();
            int win = 0, lose = 0;
            double sum = 0, winSum = 0, loseSum = 0;
            for (RoundP r : rounds) {
                double v = r.ret();
                sum += v;
                if (v > 0) {
                    win++;
                    winSum += v;
                } else if (v < 0) {
                    lose++;
                    loseSum += v;
                }
            }
            double avgWinPct = win > 0 ? round(winSum / win, 2) : 0;
            double avgLosePct = lose > 0 ? round(loseSum / lose, 2) : 0;
            int stocks = strategyPcts.size();
            int winStocks = 0, beat = 0;
            double strategySum = 0, holdSum = 0;
            for (int i = 0; i < stocks; i++) {
                double s = strategyPcts.get(i);
                double h = buyHoldPcts.get(i);
                strategySum += s;
                holdSum += h;
                if (s > 0) {
                    winStocks++;
                }
                if (s > h) {
                    beat++;
                }
            }
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("rounds", n);
            m.put("winRounds", win);
            m.put("loseRounds", lose);
            m.put("roundWinRate", n > 0 ? round(win * 100.0 / n, 2) : 0);
            m.put("avgRoundPct", n > 0 ? round(sum / n, 2) : 0);
            m.put("avgWinPct", avgWinPct);
            m.put("avgLosePct", avgLosePct);
            m.put("profitLossRatio", avgLosePct != 0 ? round(Math.abs(avgWinPct / avgLosePct), 2) : 0);
            m.put("stocks", stocks);
            m.put("winStocks", winStocks);
            m.put("stockWinRate", stocks > 0 ? round(winStocks * 100.0 / stocks, 2) : 0);
            m.put("beatHoldStocks", beat);
            m.put("beatHoldRate", stocks > 0 ? round(beat * 100.0 / stocks, 2) : 0);
            m.put("avgStrategyPct", stocks > 0 ? round(strategySum / stocks, 2) : 0);
            m.put("avgBuyHoldPct", stocks > 0 ? round(holdSum / stocks, 2) : 0);
            Map<String, GradeAgg> grades = new TreeMap<>();
            for (RoundP r : rounds) {
                String g = r.grade() == null ? "C" : r.grade();
                grades.computeIfAbsent(g, k -> new GradeAgg()).add(r);
            }
            Map<String, Object> gradeMap = new LinkedHashMap<>();
            for (Map.Entry<String, GradeAgg> e : grades.entrySet()) {
                gradeMap.put(e.getKey(), e.getValue().toMap());
            }
            m.put("grades", gradeMap);
            Map<String, Object> yearMap = new LinkedHashMap<>();
            for (Map.Entry<String, YearAgg> e : years.entrySet()) {
                yearMap.put(e.getKey(), e.getValue().toMap());
            }
            m.put("years", yearMap);
            return m;
        }
    }
}
