package com.mk.stockadvisor.model;

/**
 * 单根日K线（前复权）
 */
public record Candle(String date, double open, double close,
                     double high, double low, double volume) {
}
