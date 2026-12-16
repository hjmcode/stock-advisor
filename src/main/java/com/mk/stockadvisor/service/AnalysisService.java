package com.mk.stockadvisor.service;

import com.mk.stockadvisor.model.Advice;
import com.mk.stockadvisor.model.Candle;
import com.mk.stockadvisor.model.Signal;
import com.mk.stockadvisor.model.StockAnalysis;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.util.ArrayList;
import java.util.List;

/**
 * 信号生成与综合建议
 * <p>
 * 买入：MA5 上穿 MA20（均线金叉），或 MACD 金叉且 RSI &lt; 70
 * 卖出：MA5 下穿 MA20（均线死叉），或 MACD 死叉且 RSI &gt; 30
 */
@Slf4j
@Service
public class AnalysisService {

    /**
     * 买入信号过滤档位（卖出不过滤）：
     * - STANDARD 标准：ADX≥25 + 0.5×ATR幅度 + 10日冷却（激进过滤，频次低）
     * - LOOSE 宽松：ADX≥20 + 0.3×ATR幅度 + 5日冷却（频次约提升3~4倍）
     * - OFF 关闭：不过滤
     */
    public enum FilterPreset {
        OFF(0, 0, 0),
        LOOSE(20, 0.3, 5),
        STANDARD(25, 0.5, 10);

        public final double adxMin;
        public final double atrMult;
        public final int cooldownDays;

        FilterPreset(double adxMin, double atrMult, int cooldownDays) {
            this.adxMin = adxMin;
            this.atrMult = atrMult;
            this.cooldownDays = cooldownDays;
        }

        public boolean enabled() {
            return this != OFF;
        }

        /** 兼容旧布尔参数与新旧取值 */
        public static FilterPreset parse(String value) {
            if (value == null) {
                return STANDARD;
            }
            return switch (value.trim().toLowerCase()) {
                case "off", "false", "0" -> OFF;
                case "loose" -> LOOSE;
                default -> STANDARD; // standard/on/true/1 及其它取值
            };
        }
    }

    private final IndicatorService indicatorService;

    public AnalysisService(IndicatorService indicatorService) {
        this.indicatorService = indicatorService;
    }

    public StockAnalysis analyze(String symbol, String name, List<Candle> candles, FilterPreset preset) {
        boolean filtered = preset.enabled();
        int n = candles.size();
        double[] close = new double[n];
        double[] high = new double[n];
        double[] low = new double[n];
        for (int i = 0; i < n; i++) {
            close[i] = candles.get(i).close();
            high[i] = candles.get(i).high();
            low[i] = candles.get(i).low();
        }

        double[] ma5 = indicatorService.sma(close, 5);
        double[] ma10 = indicatorService.sma(close, 10);
        double[] ma20 = indicatorService.sma(close, 20);
        double[] ma60 = indicatorService.sma(close, 60);
        double[] rsi = indicatorService.rsi(close, 14);
        double[][] macd = indicatorService.macd(close);
        double[] dif = macd[0];
        double[] dea = macd[1];

        // 信号过滤所需指标（未开启过滤时不计算）
        double[] atr = filtered ? indicatorService.atr(high, low, close, 14) : null;
        double[] adx = filtered ? indicatorService.adx(high, low, close, 14) : null;

        List<Signal> signals = buildSignals(candles, ma5, ma20, rsi, dif, dea, atr, adx, preset);
        Advice advice = buildAdvice(candles, rsi, signals);

        long buyCnt = signals.stream().filter(s -> "BUY".equals(s.type())).count();
        log.info("[分析] {} 档位={} K线{}根 → 信号{}个(买{} 卖{})",
                symbol, preset.name().toLowerCase(), n, signals.size(), buyCnt, signals.size() - buyCnt);

        return new StockAnalysis(
                symbol,
                name,
                preset.name().toLowerCase(),
                candles.stream().map(Candle::date).toList(),
                toKline(candles),
                toList(candles.stream().mapToDouble(Candle::volume).toArray(), 0),
                toList(ma5, 2), toList(ma10, 2), toList(ma20, 2), toList(ma60, 2),
                toList(rsi, 1),
                toList(dif, 2), toList(macd[1], 2), toList(macd[2], 2),
                signals, advice);
    }

    /**
     * 生成买卖信号。开启过滤时对买入信号应用三重过滤（按档位参数）：
     * 1) ADX 趋势闸门（震荡市静默）
     * 2) 均线交叉类信号需 |MA5-MA20| >= atrMult*ATR（消灭贴线噪声交叉）
     * 3) 距上一有效信号 >= cooldownDays 交易日（冷却，防连续打脸）
     * 卖出信号不过滤（风险控制优先）。
     */
    private List<Signal> buildSignals(List<Candle> candles, double[] ma5, double[] ma20,
                                      double[] rsi, double[] dif, double[] dea,
                                      double[] atr, double[] adx, FilterPreset preset) {
        boolean filtered = preset.enabled();
        List<Signal> signals = new ArrayList<>();
        int lastKeptIndex = -1;
        for (int i = 1; i < candles.size(); i++) {
            if (Double.isNaN(ma20[i - 1]) || Double.isNaN(dea[i - 1])) {
                continue; // 指标尚未就绪
            }
            boolean maGold = ma5[i - 1] <= ma20[i - 1] && ma5[i] > ma20[i];
            boolean maDead = ma5[i - 1] >= ma20[i - 1] && ma5[i] < ma20[i];
            boolean macdGold = dif[i - 1] <= dea[i - 1] && dif[i] > dea[i];
            boolean macdDead = dif[i - 1] >= dea[i - 1] && dif[i] < dea[i];

            Candle c = candles.get(i);
            List<String> buyReasons = new ArrayList<>();
            if (maGold) {
                buyReasons.add("MA5上穿MA20(均线金叉)");
            }
            if (macdGold && rsi[i] < 70) {
                buyReasons.add("MACD金叉且RSI未超买");
            }

            if (!buyReasons.isEmpty()) {
                if (filtered && !passesBuyFilter(i, maGold, ma5, ma20, atr, adx, lastKeptIndex, preset)) {
                    continue; // 被过滤器拦截
                }
                if (filtered) {
                    buyReasons.add("已过滤:ADX≥" + (int) preset.adxMin + "+幅度/冷却");
                }
                signals.add(new Signal(i, c.date(), "BUY", round(c.close(), 3),
                        String.join(" + ", buyReasons)));
                lastKeptIndex = i;
                continue;
            }

            List<String> sellReasons = new ArrayList<>();
            if (maDead) {
                sellReasons.add("MA5下穿MA20(均线死叉)");
            }
            if (macdDead && rsi[i] > 30) {
                sellReasons.add("MACD死叉且RSI未超卖");
            }
            if (!sellReasons.isEmpty()) {
                signals.add(new Signal(i, c.date(), "SELL", round(c.close(), 3),
                        String.join(" + ", sellReasons)));
                lastKeptIndex = i;
            }
        }
        return signals;
    }

    /**
     * 买入信号三重过滤（参数来自过滤档位）
     */
    private boolean passesBuyFilter(int i, boolean maCross, double[] ma5, double[] ma20,
                                    double[] atr, double[] adx, int lastKeptIndex, FilterPreset preset) {
        // 1) ADX 趋势闸门：ADX>=adxMin 才允许开仓（ADX 未知也拦截）
        if (Double.isNaN(adx[i]) || adx[i] < preset.adxMin) {
            return false;
        }
        // 2) 均线交叉幅度：|MA5-MA20| >= atrMult*ATR（仅约束均线交叉类信号）
        if (maCross && !Double.isNaN(atr[i])
                && Math.abs(ma5[i] - ma20[i]) < preset.atrMult * atr[i]) {
            return false;
        }
        // 3) 冷却期：距上一有效信号 >= cooldownDays 交易日
        if (lastKeptIndex >= 0 && i - lastKeptIndex < preset.cooldownDays) {
            return false;
        }
        return true;
    }

    private Advice buildAdvice(List<Candle> candles, double[] rsi, List<Signal> signals) {
        int last = candles.size() - 1;
        double lastRsi = rsi[last];
        String rsiState = lastRsi > 70 ? "超买(>70)" : (lastRsi < 30 ? "超卖(<30)" : "中性");

        Signal lastSignal = signals.isEmpty() ? null : signals.get(signals.size() - 1);
        String suggestion;
        if (lastSignal == null) {
            suggestion = "近段无明确买卖信号，建议观望等待";
        } else if ("BUY".equals(lastSignal.type())) {
            suggestion = "最新信号偏多(买入)" + (lastRsi > 70 ? "，但当前RSI超买，不宜追高" : "，可考虑分批建仓/持股");
        } else {
            suggestion = "最新信号偏空(卖出)" + (lastRsi < 30 ? "，但当前RSI超卖，继续杀跌需谨慎" : "，可考虑减仓或离场观望");
        }

        return new Advice(candles.get(last).date(), round(candles.get(last).close(), 3),
                round(lastRsi, 1), rsiState, suggestion, lastSignal);
    }

    private List<List<Double>> toKline(List<Candle> candles) {
        List<List<Double>> result = new ArrayList<>(candles.size());
        for (Candle c : candles) {
            result.add(List.of(round(c.open(), 3), round(c.close(), 3),
                    round(c.low(), 3), round(c.high(), 3)));
        }
        return result;
    }

    /**
     * double[] 转可序列化列表，NaN -> null
     */
    private List<Double> toList(double[] arr, int digits) {
        List<Double> result = new ArrayList<>(arr.length);
        for (double v : arr) {
            result.add(Double.isNaN(v) ? null : round(v, digits));
        }
        return result;
    }

    private double round(double v, int digits) {
        double factor = Math.pow(10, digits);
        return Math.round(v * factor) / factor;
    }
}
