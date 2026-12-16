package com.mk.stockadvisor.model;

/**
 * 综合建议
 */
public record Advice(String date, double close, double rsi, String rsiState,
                     String suggestion, Signal lastSignal) {
}
