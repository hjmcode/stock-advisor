package com.mk.stockadvisor.service;

import org.springframework.stereotype.Service;

import java.util.Arrays;

/**
 * 技术指标计算：MA / RSI(Wilder) / MACD(12,26,9)
 * 约定：无法计算的早期位置填 NaN，由上层转为 null 输出。
 */
@Service
public class IndicatorService {

    /**
     * 简单移动平均
     */
    public double[] sma(double[] close, int period) {
        double[] ma = new double[close.length];
        double sum = 0;
        for (int i = 0; i < close.length; i++) {
            sum += close[i];
            if (i >= period) {
                sum -= close[i - period];
            }
            ma[i] = i >= period - 1 ? sum / period : Double.NaN;
        }
        return ma;
    }

    /**
     * RSI（Wilder 平滑）
     */
    public double[] rsi(double[] close, int period) {
        double[] rsi = new double[close.length];
        double avgGain = 0;
        double avgLoss = 0;
        for (int i = 0; i < close.length; i++) {
            rsi[i] = Double.NaN;
            if (i == 0) {
                continue;
            }
            double change = close[i] - close[i - 1];
            double gain = Math.max(change, 0);
            double loss = Math.max(-change, 0);
            if (i <= period) {
                // 初始窗口内的累积平均
                avgGain += gain / period;
                avgLoss += loss / period;
                if (i == period) {
                    rsi[i] = computeRsi(avgGain, avgLoss);
                }
            } else {
                avgGain = (avgGain * (period - 1) + gain) / period;
                avgLoss = (avgLoss * (period - 1) + loss) / period;
                rsi[i] = computeRsi(avgGain, avgLoss);
            }
        }
        return rsi;
    }

    /**
     * MACD，返回 [DIF, DEA, HIST(柱=2*(DIF-DEA))]
     * 前 25 期 EMA 未稳定，置 NaN
     */
    public double[][] macd(double[] close) {
        int n = close.length;
        double[] ema12 = ema(close, 12);
        double[] ema26 = ema(close, 26);
        double[] dif = new double[n];
        double[] dea = new double[n];
        double[] hist = new double[n];
        double[] deaSource = new double[n];

        for (int i = 0; i < n; i++) {
            dif[i] = Double.NaN;
            dea[i] = Double.NaN;
            hist[i] = Double.NaN;
            if (i >= 25) {
                dif[i] = ema12[i] - ema26[i];
                deaSource[i] = dif[i];
            } else {
                deaSource[i] = Double.NaN;
            }
        }
        // DEA = DIF 的 9 期 EMA（从 DIF 有效处开始）
        int start = 25;
        if (n > start) {
            double k = 2.0 / (9 + 1);
            dea[start] = dif[start];
            for (int i = start + 1; i < n; i++) {
                dea[i] = dif[i] * k + dea[i - 1] * (1 - k);
            }
            for (int i = start; i < n; i++) {
                hist[i] = 2 * (dif[i] - dea[i]);
            }
        }
        return new double[][]{dif, dea, hist};
    }

    private double[] ema(double[] x, int span) {
        double k = 2.0 / (span + 1);
        double[] e = new double[x.length];
        e[0] = x[0];
        for (int i = 1; i < x.length; i++) {
            e[i] = x[i] * k + e[i - 1] * (1 - k);
        }
        return e;
    }

    private double computeRsi(double avgGain, double avgLoss) {
        if (avgLoss == 0) {
            return 100;
        }
        double rs = avgGain / avgLoss;
        return 100 - 100 / (1 + rs);
    }

    /**
     * ATR(period)：真实波幅的 Wilder 平滑
     */
    public double[] atr(double[] high, double[] low, double[] close, int period) {
        int n = close.length;
        double[] tr = new double[n];
        for (int i = 0; i < n; i++) {
            if (i == 0) {
                tr[i] = high[i] - low[i];
            } else {
                tr[i] = Math.max(high[i] - low[i],
                        Math.max(Math.abs(high[i] - close[i - 1]), Math.abs(low[i] - close[i - 1])));
            }
        }
        return wilderSmooth(tr, period);
    }

    /**
     * ADX(period)：趋势强度。前 2*period 期不可靠，为 NaN
     */
    public double[] adx(double[] high, double[] low, double[] close, int period) {
        int n = close.length;
        double[] tr = new double[n];
        double[] plusDM = new double[n];
        double[] minusDM = new double[n];
        for (int i = 0; i < n; i++) {
            if (i == 0) {
                tr[i] = high[i] - low[i];
                continue;
            }
            tr[i] = Math.max(high[i] - low[i],
                    Math.max(Math.abs(high[i] - close[i - 1]), Math.abs(low[i] - close[i - 1])));
            double up = high[i] - high[i - 1];
            double down = low[i - 1] - low[i];
            plusDM[i] = (up > down && up > 0) ? up : 0;
            minusDM[i] = (down > up && down > 0) ? down : 0;
        }
        double[] atrS = wilderSmooth(tr, period);
        double[] pdmS = wilderSmooth(plusDM, period);
        double[] mdmS = wilderSmooth(minusDM, period);

        double[] dx = new double[n];
        Arrays.fill(dx, Double.NaN);
        for (int i = 0; i < n; i++) {
            if (!Double.isNaN(atrS[i]) && atrS[i] > 0 && !Double.isNaN(pdmS[i])) {
                double pdi = 100 * pdmS[i] / atrS[i];
                double mdi = 100 * mdmS[i] / atrS[i];
                double sum = pdi + mdi;
                if (sum > 0) {
                    dx[i] = 100 * Math.abs(pdi - mdi) / sum;
                }
            }
        }
        return wilderSmoothNaN(dx, period);
    }

    /**
     * Wilder 平滑：前 period 个取均值，之后 (prev*(period-1)+x)/period
     */
    private double[] wilderSmooth(double[] x, int period) {
        int n = x.length;
        double[] out = new double[n];
        Arrays.fill(out, Double.NaN);
        double sum = 0;
        for (int i = 0; i < n; i++) {
            if (i < period) {
                sum += x[i];
                if (i == period - 1) {
                    out[i] = sum / period;
                }
            } else {
                out[i] = (out[i - 1] * (period - 1) + x[i]) / period;
            }
        }
        return out;
    }

    /**
     * 对含 NaN 前导的序列做 Wilder 平滑（用于 ADX）
     */
    private double[] wilderSmoothNaN(double[] x, int period) {
        int n = x.length;
        double[] out = new double[n];
        Arrays.fill(out, Double.NaN);
        double sum = 0;
        int count = 0;
        Double lastValue = null;
        for (int i = 0; i < n; i++) {
            if (Double.isNaN(x[i])) {
                continue;
            }
            count++;
            if (count <= period) {
                sum += x[i];
                if (count == period) {
                    out[i] = sum / period;
                    lastValue = out[i];
                }
            } else {
                out[i] = (lastValue * (period - 1) + x[i]) / period;
                lastValue = out[i];
            }
        }
        return out;
    }
}
