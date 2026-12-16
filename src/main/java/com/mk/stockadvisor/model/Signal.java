package com.mk.stockadvisor.model;

/**
 * 买卖信号
 */
public record Signal(int index, String date, String type, double price, String reason) {
}
