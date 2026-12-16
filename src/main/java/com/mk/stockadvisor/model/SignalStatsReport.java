package com.mk.stockadvisor.model;

import java.util.List;

/**
 * 信号质量统计报告：每个历史信号的实际后续收益（前视收益），按市场状态分组。
 * <p>
 * fwdK = 信号日收盘 → K个交易日后收盘的涨跌幅（%），用于检验信号质量。
 */
public record SignalStatsReport(
        String symbol,
        String name,
        String filterMode,
        String firstDate,
        String lastDate,
        int bars,
        double buyHoldPct,              // 基准：自首信号日起买入持有收益（%）
        double strategyPct,             // 跟随全部信号的收益率（%，与主页模拟同口径）
        int roundTrips,                 // 平仓回合数（卖出+止损）
        double maxCost,                 // 持仓成本峰值（最大资金占用，元）
        double totalFee,                // 累计费用（佣金+印花税，元）
        List<String> dates,
        List<Double> closes,            // 收盘价序列（画净值曲线用）
        List<Double> equityCurve,       // 跟随信号策略净值（起始=1，持有段盯市）
        List<RoundTrip> trades,         // 每笔跟单回合
        Summary buySummary,
        Summary sellSummary,
        List<GroupRow> adxGroups,       // BUY信号按ADX分组
        List<GroupRow> rsiGroups,       // BUY信号按RSI分组
        List<GroupRow> trendGroups,     // BUY信号按价格与MA60关系分组
        List<SignalRow> signals) {

    /**
     * 跟单回合：按主页同口径（次日开盘±0.1%滑点、佣金万2.5最低5元、印花税卖出0.05%ETF免、
     * 涨跌停跳过、止损8%、每笔买入1万元）模拟得到
     */
    public record RoundTrip(String type, String buyDate, String sellDate,
                            double retPct, int holdingDays, String grade) {
    }

    /**
     * 单个信号的后续收益明细。null 表示数据不足（临近数据末端）。
     */
    public record SignalRow(String date, String type, double price,
                            Double adx, Double rsi, Boolean aboveMa60,
                            Double fwd5, Double fwd10, Double fwd20, Double fwd60) {
    }

    /**
     * 汇总：winRate20 对 BUY 为 fwd20>0 占比，对 SELL 为 fwd20<0 占比（卖出正确=之后跌）。
     */
    public record Summary(int count, int withFwd, double winRate20,
                          double avgFwd20, double avgFwd60,
                          double bestFwd20, double worstFwd20) {
    }

    /**
     * 分组统计（仅BUY信号）
     */
    public record GroupRow(String group, int count, double winRate20,
                           double avgFwd20, double avgFwd60) {
    }
}
