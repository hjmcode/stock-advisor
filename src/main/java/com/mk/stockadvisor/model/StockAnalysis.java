package com.mk.stockadvisor.model;

import java.util.List;

/**
 * 前端展示用的完整分析结果
 */
public record StockAnalysis(
        String symbol,
        String name,
        String filterMode,           // off / loose / standard
        List<String> dates,
        List<List<Double>> kline,      // [open, close, low, high]
        List<Double> volume,
        List<Double> ma5,
        List<Double> ma10,
        List<Double> ma20,
        List<Double> ma60,
        List<Double> rsi,
        List<Double> dif,
        List<Double> dea,
        List<Double> hist,
        List<Signal> signals,
        Advice advice) {
}
