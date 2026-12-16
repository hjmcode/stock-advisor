package com.mk.stockadvisor.service;

import com.mk.stockadvisor.model.Candle;
import com.mk.stockadvisor.model.Signal;
import com.mk.stockadvisor.model.SignalStatsReport;
import com.mk.stockadvisor.model.SignalStatsReport.GroupRow;
import com.mk.stockadvisor.model.SignalStatsReport.RoundTrip;
import com.mk.stockadvisor.model.SignalStatsReport.SignalRow;
import com.mk.stockadvisor.model.SignalStatsReport.Summary;
import com.mk.stockadvisor.model.StockAnalysis;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;

/**
 * 信号质量统计：对历史信号逐个计算前视收益（信号日收盘→N日后收盘），
 * 并按市场状态（ADX/RSI/价格与MA60关系）分组统计胜率与均值。
 * <p>
 * 用途：把"历史数据里找规律"变成可检验的条件概率，而非曲线拟合。
 * 注意：全部为样本内统计，须警惕过拟合；结论应做样本外验证。
 */
@Slf4j
@Service
public class SignalStatsService {

    private final MarketDataService marketDataService;
    private final AnalysisService analysisService;
    private final IndicatorService indicatorService;

    public SignalStatsService(MarketDataService marketDataService,
                              AnalysisService analysisService,
                              IndicatorService indicatorService) {
        this.marketDataService = marketDataService;
        this.analysisService = analysisService;
        this.indicatorService = indicatorService;
    }

    public SignalStatsReport stats(String symbol, AnalysisService.FilterPreset preset,
                                   double amount, double stopPct, String startDate) {
        List<Candle> candles = marketDataService.fetchForPage(symbol);
        return stats(symbol, marketDataService.fetchNameFast(symbol), candles, preset, amount, stopPct, startDate);
    }

    /**
     * 复用外部已取好的K线/名称做统计（全市场跟单统计 FollowStatsService 逐股复用此口径，
     * 避免二次外联与重复读取）。逻辑与单股版完全一致。
     */
    public SignalStatsReport stats(String symbol, String name, List<Candle> candles,
                                   AnalysisService.FilterPreset preset,
                                   double amount, double stopPct, String startDate) {
        StockAnalysis analysis = analysisService.analyze(symbol, name, candles, preset);

        int n = candles.size();
        double[] close = new double[n];
        double[] high = new double[n];
        double[] low = new double[n];
        double[] volume = new double[n];
        for (int i = 0; i < n; i++) {
            close[i] = candles.get(i).close();
            high[i] = candles.get(i).high();
            low[i] = candles.get(i).low();
            volume[i] = candles.get(i).volume();
        }
        double[] rsi = indicatorService.rsi(close, 14);
        double[] ma60 = indicatorService.sma(close, 60);
        double[] ma20 = indicatorService.sma(close, 20);
        double[] adx = indicatorService.adx(high, low, close, 14);

        // 明细：每个信号的前视收益与状态
        List<SignalRow> rows = new ArrayList<>();
        for (Signal s : analysis.signals()) {
            int i = s.index();
            Double adxVal = Double.isNaN(adx[i]) ? null : round(adx[i], 1);
            Double rsiVal = Double.isNaN(rsi[i]) ? null : round(rsi[i], 1);
            Boolean aboveMa60 = Double.isNaN(ma60[i]) ? null : close[i] > ma60[i];
            rows.add(new SignalRow(s.date(), s.type(), s.price(), adxVal, rsiVal, aboveMa60,
                    fwd(close, i, 5), fwd(close, i, 10), fwd(close, i, 20), fwd(close, i, 60)));
        }

        // ---- 信号索引表与起点（默认首信号；可指定起始日=信号日或任意交易日）
        int[] sigType = new int[n]; // 0无 1买 2卖
        for (Signal s : analysis.signals()) {
            sigType[s.index()] = "BUY".equals(s.type()) ? 1 : 2;
        }
        int start = analysis.signals().isEmpty() ? 0 : analysis.signals().get(0).index();
        boolean customStart = false;
        if (startDate != null && !startDate.isBlank()) {
            boolean matchedSignal = false;
            for (Signal s : analysis.signals()) {
                if (s.date().equals(startDate)) {
                    start = s.index();
                    matchedSignal = true;
                    break;
                }
            }
            if (!matchedSignal) {
                // 非信号日：按任意交易日定位（主页点K线选定的自定义起点）
                for (int i = 0; i < n; i++) {
                    if (candles.get(i).date().equals(startDate)) {
                        start = i;
                        customStart = true;
                        break;
                    }
                }
            }
        }

        // ---- 跟随信号策略模拟（与主分析页"从此买入"完全同口径）----
        // 次日开盘撮合±0.1%滑点；佣金万2.5(最低5元)；印花税卖出0.05%(ETF免)；
        // 涨跌停跳过(创业板/科创20%，其余10%)；止损收盘触发次日开盘清仓；每笔买入指定金额
        final double commRate = 0.00025, commMin = 5.0, stampRate = 0.0005, slip = 0.001;
        boolean isEtf = symbol.charAt(0) == '5' || symbol.charAt(0) == '1';
        double limitRate = (symbol.startsWith("300") || symbol.startsWith("688")) ? 0.20 : 0.10;

        // 与主页模拟同数据口径：kline价格统一3位小数（腾讯原始价即3位），两边一致
        double[] open = new double[n];
        double[] closeR = new double[n];
        for (int i = 0; i < n; i++) {
            open[i] = round(candles.get(i).open(), 3);
            closeR[i] = round(close[i], 3);
        }

        double shares = 0, cost = 0, maxCost = 0, realized = 0, totalFee = 0;
        int lastBuyNi = -1;
        String lastBuyGrade = null; // 回合归属：按最后一笔加仓的买点等级
        double[] eq = new double[n]; // 逐日累计收益率（按当日成本峰值归一）
        List<RoundTrip> trades = new ArrayList<>();

        // 自定义起点：起点次日开盘先买入一笔（与信号成交同口径），起点当日信号不重复处理
        if (customStart) {
            int ni = start + 1;
            if (ni < n && open[ni] / closeR[start] - 1 < limitRate - 1e-4) {
                double exec = open[ni] * (1 + slip);
                double fee = Math.max(amount * commRate, commMin);
                shares += amount / exec;
                cost += amount + fee;
                totalFee += fee;
                maxCost = Math.max(maxCost, cost);
                lastBuyNi = ni;
            }
        }

        for (int i = customStart ? start + 1 : start; i < n; i++) {
            // 1. 止损：收盘价跌破含费均价的(1-8%)，次日开盘清仓
            if (stopPct > 0 && shares > 1e-9 && closeR[i] <= (cost / shares) * (1 - stopPct)) {
                int ni = i + 1;
                if (ni < n && open[ni] / closeR[i] - 1 > -(limitRate - 1e-4)) {
                    double exec = open[ni] * (1 - slip);
                    double gross = shares * exec;
                    double fee = Math.max(gross * commRate, commMin);
                    double stamp = isEtf ? 0 : gross * stampRate;
                    double profit = gross - fee - stamp - cost;
                    realized += profit;
                    totalFee += fee + stamp;
                    if (lastBuyNi >= 0) {
                        trades.add(new RoundTrip("STOP", candles.get(lastBuyNi).date(),
                                candles.get(ni).date(),
                                round(cost > 1e-9 ? profit / cost * 100 : 0, 2), ni - lastBuyNi,
                                lastBuyGrade));
                    }
                    shares = 0;
                    cost = 0;
                    lastBuyNi = -1;
                }
            }
            // 2. 信号次日开盘撮合
            if (sigType[i] == 1) { // BUY
                int ni = i + 1;
                if (ni < n && open[ni] / closeR[i] - 1 < limitRate - 1e-4) {
                    double exec = open[ni] * (1 + slip);
                    double fee = Math.max(amount * commRate, commMin);
                    shares += amount / exec;
                    cost += amount + fee;
                    totalFee += fee;
                    maxCost = Math.max(maxCost, cost);
                    lastBuyNi = ni; // 回合归属：每笔卖出对应最近一次买入
                    lastBuyGrade = buyGrade(i, close, ma20, ma60, rsi, volume);
                }
            } else if (sigType[i] == 2 && shares > 1e-9) { // SELL（市值不足1万跳过）
                int ni = i + 1;
                if (ni < n && open[ni] / closeR[i] - 1 > -(limitRate - 1e-4)
                        && shares * open[ni] * (1 - slip) >= amount - 0.01) {
                    double exec = open[ni] * (1 - slip);
                    double soldShares = amount / exec;
                    double gross = soldShares * exec;
                    double fee = Math.max(gross * commRate, commMin);
                    double stamp = isEtf ? 0 : gross * stampRate;
                    double proceeds = gross - fee - stamp;
                    double soldCost = cost * (soldShares / shares);
                    realized += proceeds - soldCost;
                    totalFee += fee + stamp;
                    if (lastBuyNi >= 0) {
                        trades.add(new RoundTrip("SELL", candles.get(lastBuyNi).date(),
                                candles.get(ni).date(),
                                round(soldCost > 1e-9 ? (proceeds - soldCost) / soldCost * 100 : 0, 2),
                                ni - lastBuyNi, lastBuyGrade));
                    }
                    shares -= soldShares;
                    cost -= soldCost;
                    if (shares <= 1e-9) {
                        shares = 0;
                        lastBuyNi = -1;
                    }
                }
            }
            // 3. 逐日盯市：累计收益（已实现+浮动）/ 当日成本峰值
            eq[i] = maxCost > 1e-9 ? round((realized + shares * closeR[i] - cost) / maxCost * 100, 2) : 0;
        }
        double strategyPct = maxCost > 1e-9
                ? round((realized + shares * closeR[n - 1] - cost) / maxCost * 100, 2) : 0;

        // 基准：自首信号日收盘买入持有至最新（与策略同时点起步，才可比）
        double buyHoldPct = round((closeR[n - 1] / closeR[start] - 1) * 100, 2);

        List<Double> closesList = new ArrayList<>(n);
        List<Double> eqList = new ArrayList<>(n);
        List<String> dates = new ArrayList<>(n);
        for (int i = 0; i < n; i++) {
            closesList.add(round(close[i], 3));
            eqList.add(i < start ? 0.0 : eq[i]);
            dates.add(candles.get(i).date());
        }

        log.info("[统计] {} 档位={} 起点={} 平仓{}笔 跟单{}% vs 持有{}%",
                symbol, preset.name().toLowerCase(),
                (startDate != null && !startDate.isBlank()) ? startDate : "首信号",
                trades.size(), strategyPct, buyHoldPct);

        return new SignalStatsReport(
                symbol, analysis.name(), preset.name().toLowerCase(),
                candles.get(0).date(), candles.get(n - 1).date(), n,
                buyHoldPct, strategyPct, trades.size(),
                round(maxCost, 0), round(totalFee, 0),
                dates, closesList, eqList, trades,
                summary(rows, "BUY", true), summary(rows, "SELL", false),
                groupByAdx(rows), groupByRsi(rows), groupByTrend(rows),
                rows);
    }

    // ---------------------------------------------------------------- 前视收益
    /** 持续放量：近5日均量 >= 之前20日均量×1.4（与页面/扫描同口径） */
    private static final int VOL_SHORT = 5;
    private static final int VOL_BASE = 20;
    private static final double VOL_SURGE_RATIO = 1.4;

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

    /**
     * 买点质量分档（与扫描/页面同口径）：
     * A 超级 = 收盘>MA60 + MA20>=MA60多头排列 + RSI<65 未超买 + 近5日均量>=前20日均量×1.4；
     * B 比较 = 站上60日线 或 RSI<50 低位启动（原A级未放量降为B）；否则 C 一般。指标NaN按C处理。
     */
    private static String buyGrade(int i, double[] close, double[] ma20, double[] ma60,
                                   double[] rsi, double[] volume) {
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
     * 信号日收盘 → horizon 个交易日后收盘的涨跌幅（%）。数据不足返回 null。
     */
    private Double fwd(double[] close, int i, int horizon) {
        if (i + horizon >= close.length) {
            return null;
        }
        return round((close[i + horizon] / close[i] - 1) * 100, 2);
    }

    // ---------------------------------------------------------------- 汇总
    /**
     * @param winWhenUp true=BUY（之后涨才算赢）；false=SELL（之后跌才算卖对）
     */
    private Summary summary(List<SignalRow> rows, String type, boolean winWhenUp) {
        List<SignalRow> of = rows.stream().filter(r -> type.equals(r.type())).toList();
        List<SignalRow> with20 = of.stream().filter(r -> r.fwd20() != null).toList();
        if (of.isEmpty()) {
            return new Summary(0, 0, 0, 0, 0, 0, 0);
        }
        double winRate = with20.isEmpty() ? 0 : 100.0 * with20.stream()
                .filter(r -> winWhenUp ? r.fwd20() > 0 : r.fwd20() < 0).count() / with20.size();
        double avg20 = with20.stream().mapToDouble(SignalRow::fwd20).average().orElse(0);
        double best20 = with20.stream().mapToDouble(SignalRow::fwd20).max().orElse(0);
        double worst20 = with20.stream().mapToDouble(SignalRow::fwd20).min().orElse(0);
        double avg60 = of.stream().filter(r -> r.fwd60() != null)
                .mapToDouble(SignalRow::fwd60).average().orElse(0);
        return new Summary(of.size(), with20.size(),
                round(winRate, 1), round(avg20, 2), round(avg60, 2),
                round(best20, 2), round(worst20, 2));
    }

    // ---------------------------------------------------------------- 分组（仅BUY）
    private List<GroupRow> groupByAdx(List<SignalRow> rows) {
        List<GroupRow> result = new ArrayList<>();
        result.add(group(rows, "ADX<20", r -> r.adx() != null && r.adx() < 20));
        result.add(group(rows, "20≤ADX<25", r -> r.adx() != null && r.adx() >= 20 && r.adx() < 25));
        result.add(group(rows, "25≤ADX<30", r -> r.adx() != null && r.adx() >= 25 && r.adx() < 30));
        result.add(group(rows, "ADX≥30", r -> r.adx() != null && r.adx() >= 30));
        result.add(group(rows, "ADX未知", r -> r.adx() == null));
        return result;
    }

    private List<GroupRow> groupByRsi(List<SignalRow> rows) {
        List<GroupRow> result = new ArrayList<>();
        result.add(group(rows, "RSI<30", r -> r.rsi() != null && r.rsi() < 30));
        result.add(group(rows, "30≤RSI<50", r -> r.rsi() != null && r.rsi() >= 30 && r.rsi() < 50));
        result.add(group(rows, "50≤RSI<70", r -> r.rsi() != null && r.rsi() >= 50 && r.rsi() < 70));
        result.add(group(rows, "RSI≥70", r -> r.rsi() != null && r.rsi() >= 70));
        return result;
    }

    private List<GroupRow> groupByTrend(List<SignalRow> rows) {
        List<GroupRow> result = new ArrayList<>();
        result.add(group(rows, "价格>MA60", r -> Boolean.TRUE.equals(r.aboveMa60())));
        result.add(group(rows, "价格<MA60", r -> Boolean.FALSE.equals(r.aboveMa60())));
        return result;
    }

    private GroupRow group(List<SignalRow> rows, String label, java.util.function.Predicate<SignalRow> matcher) {
        List<SignalRow> of = rows.stream()
                .filter(r -> "BUY".equals(r.type()) && matcher.test(r)).toList();
        List<SignalRow> with20 = of.stream().filter(r -> r.fwd20() != null).toList();
        if (with20.isEmpty()) {
            return new GroupRow(label, of.size(), 0, 0, 0);
        }
        double winRate = 100.0 * with20.stream().filter(r -> r.fwd20() > 0).count() / with20.size();
        double avg20 = with20.stream().mapToDouble(SignalRow::fwd20).average().orElse(0);
        double avg60 = of.stream().filter(r -> r.fwd60() != null)
                .mapToDouble(SignalRow::fwd60).average().orElse(0);
        return new GroupRow(label, of.size(), round(winRate, 1), round(avg20, 2), round(avg60, 2));
    }

    private double round(double v, int digits) {
        double factor = Math.pow(10, digits);
        return Math.round(v * factor) / factor;
    }
}
