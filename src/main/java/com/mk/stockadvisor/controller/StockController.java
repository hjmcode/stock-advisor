package com.mk.stockadvisor.controller;

import com.mk.stockadvisor.model.Candle;
import com.mk.stockadvisor.model.StockAnalysis;
import com.mk.stockadvisor.service.AnalysisService;
import com.mk.stockadvisor.service.DailyRecommendService;
import com.mk.stockadvisor.service.FollowStatsService;
import com.mk.stockadvisor.service.MarketDataService;
import com.mk.stockadvisor.service.ScanService;
import com.mk.stockadvisor.service.SignalStatsService;
import com.mk.stockadvisor.service.StockMetaService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

@Slf4j
@RestController
@RequestMapping("/api")
public class StockController {

    private static final String SYMBOL_PATTERN = "\\d{6}";

    private final MarketDataService marketDataService;
    private final AnalysisService analysisService;
    private final SignalStatsService signalStatsService;
    private final ScanService scanService;
    private final StockMetaService stockMetaService;
    private final FollowStatsService followStatsService;
    private final DailyRecommendService dailyRecommendService;

    public StockController(MarketDataService marketDataService, AnalysisService analysisService,
                           SignalStatsService signalStatsService, ScanService scanService,
                           StockMetaService stockMetaService, FollowStatsService followStatsService,
                           DailyRecommendService dailyRecommendService) {
        this.marketDataService = marketDataService;
        this.analysisService = analysisService;
        this.signalStatsService = signalStatsService;
        this.scanService = scanService;
        this.stockMetaService = stockMetaService;
        this.followStatsService = followStatsService;
        this.dailyRecommendService = dailyRecommendService;
    }

    /** 可选交易日（最近21个，最新在前），供日期选择器 */
    @GetMapping("/daily-dates")
    public ResponseEntity<?> dailyDates() {
        return ResponseEntity.ok(Map.of("dates", dailyRecommendService.availableDates(),
                "latest", dailyRecommendService.getLatestTradingDate()));
    }

    /** 每日推荐：模型1(回踩金叉)/模型2(底部放量) 指定交易日买点 + 卖出提醒；当天实时，历史走缓存 */
    @GetMapping("/daily-recommend")
    public ResponseEntity<?> dailyRecommend(@RequestParam(required = false) String date) {
        Map<String, Object> body = new HashMap<>(
                date == null || date.isBlank()
                        ? dailyRecommendService.get()
                        : dailyRecommendService.getForDate(date));
        body.put("running", dailyRecommendService.isRunning());
        return ResponseEntity.ok(body);
    }

    /** 手动刷新每日推荐（异步） */
    @PostMapping("/daily-recommend/refresh")
    public ResponseEntity<?> refreshDailyRecommend() {
        boolean started = dailyRecommendService.refreshAsync();
        return ResponseEntity.ok(Map.of("started", started,
                "message", started ? "已开始计算今日推荐" : "计算进行中，请稍候"));
    }

    /** 历史推荐全量预热（异步）：21~26全部交易日算好并落盘，页面查历史秒开 */
    @PostMapping("/daily-recommend/prewarm")
    public ResponseEntity<?> prewarmDailyRecommend() {
        boolean started = dailyRecommendService.prewarmHistoryAsync();
        return ResponseEntity.ok(Map.of("started", started,
                "message", started ? "已开始预热全部历史推荐" : "预热进行中，请稍候"));
    }

    /** 预热进度 */
    @GetMapping("/daily-recommend/prewarm-status")
    public ResponseEntity<?> prewarmStatus() {
        return ResponseEntity.ok(Map.of("running", dailyRecommendService.isPrewarmRunning(),
                "status", dailyRecommendService.getPrewarmStatus()));
    }

    /** 当前跟踪的持仓 */
    @GetMapping("/daily-holdings")
    public ResponseEntity<?> dailyHoldings() {
        return ResponseEntity.ok(dailyRecommendService.getHoldings());
    }

    /** 持仓汇总：最大持仓金额、合计成本等 */
    @GetMapping("/daily-holdings/summary")
    public ResponseEntity<?> dailyHoldingsSummary() {
        return ResponseEntity.ok(dailyRecommendService.getHoldingSummary());
    }

    /** 确认买入，加入买卖点跟踪 */
    @PostMapping("/daily-holdings")
    public ResponseEntity<?> addDailyHolding(@RequestParam String symbol,
                                             @RequestParam String name,
                                             @RequestParam int model,
                                             @RequestParam String buyDate,
                                             @RequestParam double buyPrice) {
        boolean ok = dailyRecommendService.addHolding(symbol, name, model, buyDate, buyPrice);
        return ResponseEntity.ok(Map.of("added", ok,
                "message", ok ? "已加入跟踪" : "该持仓已存在"));
    }

    /** 按介入日期批量回填：从该日到最新交易日的双模型Top2全部加入跟踪 */
    @PostMapping("/daily-holdings/batch")
    public ResponseEntity<?> batchDailyHoldings(@RequestParam String from) {
        return ResponseEntity.ok(dailyRecommendService.batchAddHoldings(from));
    }

    /** 删除一条买卖点跟踪 */
    @DeleteMapping("/daily-holdings")
    public ResponseEntity<?> deleteDailyHolding(@RequestParam String symbol,
                                                @RequestParam int model,
                                                @RequestParam String buyDate) {
        boolean ok = dailyRecommendService.deleteHolding(symbol, model, buyDate);
        return ResponseEntity.ok(Map.of("deleted", ok,
                "message", ok ? "已删除跟踪" : "未找到该持仓"));
    }

    @GetMapping("/stock/{symbol}")
    public ResponseEntity<?> stock(@PathVariable String symbol,
                                   @RequestParam(defaultValue = "standard") String filter) {
        if (!symbol.matches(SYMBOL_PATTERN)) {
            return ResponseEntity.badRequest()
                    .body(Map.of("error", "股票代码格式错误，应为6位数字，如 600519"));
        }
        List<Candle> candles;
        try {
            // 页面查询只读缓存（内存/文件），首次无缓存才外联；增量更新由定时扫描负责
            candles = marketDataService.fetchForPage(symbol);
        } catch (Exception e) {
            log.error("fetch kline failed, symbol={}", symbol, e);
            return ResponseEntity.status(502)
                    .body(Map.of("error", "获取行情失败: " + e.getMessage()));
        }
        if (candles.isEmpty()) {
            return ResponseEntity.status(404)
                    .body(Map.of("error", "未查询到数据，请确认股票代码是否正确"));
        }
        StockAnalysis analysis = analysisService.analyze(
                symbol, marketDataService.fetchNameFast(symbol), candles,
                AnalysisService.FilterPreset.parse(filter));
        return ResponseEntity.ok(analysis);
    }

    /**
     * 最近一次全市场买点扫描的三档结果（标准/宽松/关闭，含是否正在扫描）
     */
    @GetMapping("/scan")
    public ResponseEntity<?> scan() {
        Map<String, Object> body = new java.util.HashMap<>();
        body.put("running", scanService.isRunning());
        body.put("results", scanService.getResults());
        return ResponseEntity.ok(body);
    }

    /**
     * 手动触发一次全市场扫描（异步，立即返回）
     */
    @PostMapping("/scan/refresh")
    public ResponseEntity<?> refreshScan() {
        // 扫描纯读本地缓存，与预热/刷新任务互不干扰，随时可触发
        boolean started = scanService.triggerAsync();
        if (started) {
            return ResponseEntity.ok(Map.of("started", true, "message", "已开始扫描（纯缓存，秒级完成）"));
        }
        return ResponseEntity.ok(Map.of("started", false, "message", "扫描正在进行中，请稍候"));
    }

    /**
     * 股票元数据快照：行业/市场/市值/市盈率等（前端筛选条用），支持服务端过滤
     */
    @GetMapping("/meta")
    public ResponseEntity<?> meta(
            @RequestParam(name = "industries", required = false) String industries,
            @RequestParam(name = "markets", required = false) String markets,
            @RequestParam(name = "minCapYi", required = false) Double minCapYi,
            @RequestParam(name = "minAmountYi", required = false) Double minAmountYi) {
        Map<String, Object> body = new HashMap<>();
        body.put("date", stockMetaService.getQuoteDate());
        body.put("refreshing", stockMetaService.isRefreshing());
        body.put("industries", stockMetaService.getIndustries());
        List<Map<String, Object>> stocks = new ArrayList<>();
        Set<String> industrySet = csvToSet(industries);
        Set<String> marketSet = csvToSet(markets);
        for (StockMetaService.StockMeta m : stockMetaService.getSnapshot().values()) {
            if (!industrySet.isEmpty() && !industrySet.contains(m.industry())) {
                continue;
            }
            if (!marketSet.isEmpty() && !marketSet.contains(m.market())) {
                continue;
            }
            if (minCapYi != null && m.totalCapYi() < minCapYi) {
                continue;
            }
            if (minAmountYi != null && m.amountYi() < minAmountYi) {
                continue;
            }
            stocks.add(Map.ofEntries(
                    Map.entry("symbol", m.symbol()),
                    Map.entry("name", m.name()),
                    Map.entry("market", m.market()),
                    Map.entry("industry", m.industry()),
                    Map.entry("totalCapYi", m.totalCapYi()),
                    Map.entry("floatCapYi", m.floatCapYi()),
                    Map.entry("pe", m.pe()),
                    Map.entry("pb", m.pb()),
                    Map.entry("turnover", m.turnover()),
                    Map.entry("amountYi", m.amountYi()),
                    Map.entry("price", m.price())));
        }
        body.put("count", stocks.size());
        body.put("stocks", stocks);
        return ResponseEntity.ok(body);
    }

    /**
     * 手动触发元数据刷新（异步，腾讯接口全量抓取约1分钟）
     */
    @PostMapping("/meta/refresh")
    public ResponseEntity<?> refreshMeta() {
        boolean started = stockMetaService.triggerRefreshAsync();
        return ResponseEntity.ok(Map.of("started", started, "message",
                started ? "已开始刷新（腾讯全量抓取约1分钟）" : "刷新正在进行中，请稍候"));
    }

    /**
     * 最近一次全市场跟单统计（等级×回合聚合，结果随 getResult 一起返回）
     */
    @GetMapping("/follow-stats")
    public ResponseEntity<?> followStats() {
        Map<String, Object> body = new HashMap<>(followStatsService.getResult());
        body.put("running", followStatsService.isRunning());
        return ResponseEntity.ok(body);
    }

    /**
     * 手动触发一次全市场跟单统计（异步，约1分钟，纯本地缓存）
     */
    @PostMapping("/follow-stats/refresh")
    public ResponseEntity<?> refreshFollowStats() {
        boolean started = followStatsService.triggerAsync();
        return ResponseEntity.ok(Map.of("started", started, "message",
                started ? "已开始统计（约1分钟，纯本地缓存）" : "统计正在进行中，请稍候"));
    }

    /** 逗号分隔字符串 → 去空白的集合（空/null → 空集合=不过滤） */
    private static Set<String> csvToSet(String csv) {
        if (csv == null || csv.isBlank()) {
            return Set.of();
        }
        Set<String> set = new LinkedHashSet<>();
        for (String s : csv.split(",")) {
            if (!s.isBlank()) {
                set.add(s.trim());
            }
        }
        return set;
    }

    /**
     * 信号质量统计：历史信号的前视收益与分组胜率（独立统计页用）
     */
    @GetMapping("/stats/{symbol}")
    public ResponseEntity<?> stats(@PathVariable String symbol,
                                   @RequestParam(defaultValue = "standard") String filter,
                                   @RequestParam(defaultValue = "10000") double amount,
                                   @RequestParam(defaultValue = "8") double stop,
                                   @RequestParam(name = "start", required = false) String start) {
        if (!symbol.matches(SYMBOL_PATTERN)) {
            return ResponseEntity.badRequest()
                    .body(Map.of("error", "股票代码格式错误，应为6位数字，如 600519"));
        }
        double amt = Math.min(Math.max(amount, 100), 10_000_000);          // 每笔金额范围
        double stopPct = Math.min(Math.max(stop, 0), 50) / 100.0;          // 止损0~50%
        try {
            return ResponseEntity.ok(signalStatsService.stats(
                    symbol, AnalysisService.FilterPreset.parse(filter), amt, stopPct, start));
        } catch (Exception e) {
            log.error("stats failed, symbol={}", symbol, e);
            return ResponseEntity.status(502)
                    .body(Map.of("error", "统计失败: " + e.getMessage()));
        }
    }
}
