"""策略挖掘机器人：全市场网格搜索正期望交易策略。
方法：预计算指标一次 → 遍历「入场信号 × 出场规则 × 市值过滤」组合 →
      样本内(2026-07~10)训练 / 样本外(2026-11~12)验证，剔除过拟合。
成本：买入滑点0.1%+佣金万2.5最低5元；卖出滑点0.1%+佣金+印花税0.05%(ETF免)。
每笔1万元；信号收盘产生按当日收盘价近似成交(滑点覆盖执行差)；涨跌停不特别处理。
"""
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

START_DATA = '2025-06-01'      # 指标预热起始
IN_START, IN_END = '2026-07-01', '2026-10-31'   # 样本内
OUT_START, OUT_END = '2026-11-01', '2026-12-31' # 样本外
AMOUNT = 10000.0
SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005


# ---------------------------------------------------------------- 指标
def sma(a, p):
    out = np.full(len(a), np.nan)
    if len(a) < p:
        return out
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def ema(a, span):
    k = 2.0 / (span + 1)
    out = np.empty(len(a))
    out[0] = a[0]
    for i in range(1, len(a)):
        out[i] = a[i] * k + out[i-1] * (1 - k)
    return out


def rsi_wilder(a, period=14):
    n = len(a)
    out = np.full(n, np.nan)
    if n <= period:
        return out
    d = np.diff(a)
    g = np.maximum(d, 0)
    l = np.maximum(-d, 0)
    ag, al = g[:period].mean(), l[:period].mean()
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, n):
        ag = (ag * (period - 1) + g[i-1]) / period
        al = (al * (period - 1) + l[i-1]) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def rolling_max(a, p):
    out = np.full(len(a), np.nan)
    for i in range(p-1, len(a)):
        out[i] = a[i-p+1:i+1].max()
    return out


class Stock:
    __slots__ = ('symbol', 'dates', 'op', 'cl', 'hi', 'lo', 'vol', 'ma5', 'ma10', 'ma20',
                 'ma60', 'rsi', 'dif', 'dea', 'vma5', 'vma20', 'boll_lo', 'dd60',
                 'cap', 'is_etf')

    def __init__(self, symbol, bars, cap):
        self.symbol = symbol
        self.dates = [b[0] for b in bars]
        self.op = np.array([b[1] for b in bars], dtype=float)
        self.cl = np.array([b[2] for b in bars], dtype=float)
        self.hi = np.array([b[3] for b in bars], dtype=float)
        self.lo = np.array([b[4] for b in bars], dtype=float)
        self.vol = np.array([b[5] for b in bars], dtype=float)
        self.ma5, self.ma10, self.ma20, self.ma60 = (
            sma(self.cl, 5), sma(self.cl, 10), sma(self.cl, 20), sma(self.cl, 60))
        self.rsi = rsi_wilder(self.cl)
        e12, e26 = ema(self.cl, 12), ema(self.cl, 26)
        self.dif = np.full(len(self.cl), np.nan)
        self.dea = np.full(len(self.cl), np.nan)
        if len(self.cl) > 25:
            self.dif[25:] = e12[25:] - e26[25:]
            self.dea[25] = self.dif[25]
            for i in range(26, len(self.cl)):
                self.dea[i] = self.dif[i] * 0.2 + self.dea[i-1] * 0.8
        self.vma5, self.vma20 = sma(self.vol, 5), sma(self.vol, 20)
        std20 = np.full(len(self.cl), np.nan)
        for i in range(19, len(self.cl)):
            std20[i] = self.cl[i-19:i+1].std()
        self.boll_lo = self.ma20 - 2 * std20
        self.dd60 = self.cl / rolling_max(self.hi, 60) - 1
        self.cap = cap
        self.is_etf = symbol[0] in ('5', '1')


# ---------------------------------------------------------------- 入场信号（返回布尔数组，True=当日收盘触发）
def sig_rsi30(s):
    return (s.rsi < 30) & (s.cl > np.roll(s.cl, 1))


def sig_rsi38(s):
    return (s.rsi < 38) & (s.cl > s.ma20) & (s.cl > np.roll(s.cl, 1))


def sig_ma_gold(s):
    p5, p20 = np.roll(s.ma5, 1), np.roll(s.ma20, 1)
    return (p5 <= p20) & (s.ma5 > s.ma20)


def sig_macd_gold(s):
    pd, pe = np.roll(s.dif, 1), np.roll(s.dea, 1)
    return (pd <= pe) & (s.dif > s.dea) & (s.rsi < 70)


def sig_deep_dd(s):
    return (s.dd60 < -0.20) & (s.rsi < 42) & (s.cl > np.roll(s.cl, 1))


def sig_boll_rebound(s):
    return (s.cl < s.boll_lo) & (s.cl > np.roll(s.cl, 1))


def sig_vol_break(s):
    return (s.vol > s.vma20 * 2.0) & (s.cl > s.ma20) & (s.cl > np.roll(s.cl, 1))


def sig_first_ma60(s):
    return (np.roll(s.cl, 1) <= np.roll(s.ma60, 1)) & (s.cl > s.ma60) & (s.rsi < 55)


def sig_shrink_pullback(s):
    shrink = (s.vol < s.vma20 * 0.65) & (np.roll(s.vol, 1) < np.roll(s.vma20, 1) * 0.65)
    return shrink & (s.ma5 > s.ma20) & (s.cl > s.ma5)


ENTRY = {
    'RSI30反弹': sig_rsi30, 'RSI38站上20日': sig_rsi38, 'MA金叉': sig_ma_gold,
    'MACD金叉': sig_macd_gold, '深跌20%反弹': sig_deep_dd, '布林下轨反弹': sig_boll_rebound,
    '放量突破20日': sig_vol_break, '首次站上MA60': sig_first_ma60, '缩量回踩': sig_shrink_pullback,
}


# ---------------------------------------------------------------- 出场规则：返回每笔收益率(含成本)
def simulate(s, buys, exit_rule):
    """buys: 入场index数组(当日收盘触发)；次日开盘买入简化为当日收盘*1.001"""
    n = len(s.cl)
    out = []
    for i in buys:
        if i + 1 >= n:
            continue
        entry = s.cl[i] * (1 + SLIP)
        fee_b = max(AMOUNT * COMM, COMM_MIN)
        shares = AMOUNT / entry
        cost = AMOUNT + fee_b
        sell_i = None
        if exit_rule.startswith('H'):          # 固定持有N日
            days = int(exit_rule[1:])
            sell_i = min(i + days, n - 1)
        else:
            tp, sl = {'TP10SL8': (0.10, -0.08), 'TP15SL10': (0.15, -0.10),
                      'TP20SL8': (0.20, -0.08)}[exit_rule]
            for j in range(i + 1, min(i + 31, n)):
                r_h = s.hi[j] / entry - 1
                r_l = s.lo[j] / entry - 1
                if r_l <= sl:
                    sell_i = j      # 止损优先
                    break
                if r_h >= tp:
                    sell_i = j
                    break
            if sell_i is None:
                sell_i = min(i + 30, n - 1)
        exit_p = s.cl[sell_i] * (1 - SLIP)
        gross = shares * exit_p
        fee = max(gross * COMM, COMM_MIN)
        stamp = 0 if s.is_etf else gross * STAMP
        out.append(((gross - fee - stamp) / cost - 1) * 100)
    return out


# ---------------------------------------------------------------- 数据加载
def load_stocks():
    t0 = time.time()
    meta = json.load(open('data/stock-meta.json', encoding='utf-8'))['stocks']
    stocks = []
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        sym = fp.stem
        try:
            bars = [b for b in json.load(open(fp, encoding='utf-8'))['bars'] if b[0] >= START_DATA]
            if len(bars) < 90:
                continue
            cap = meta.get(sym, {}).get('totalCapYi', 0)
            stocks.append(Stock(sym, bars, cap))
        except Exception:
            continue
    print(f'加载 {len(stocks)} 只股票, 耗时 {time.time()-t0:.1f}s')
    return stocks


def in_window(d, a, b):
    return a <= d <= b


def evaluate(stocks, entry_fn, exit_rule, cap_min, period):
    rets = []
    for s in stocks:
        if cap_min > 0 and s.cap < cap_min:
            continue
        mask = entry_fn(s)
        buys = [i for i in np.where(mask)[0]
                if i > 60 and in_window(s.dates[i], *period)]
        rets.extend(simulate(s, buys, exit_rule))
    if not rets:
        return None
    arr = np.array(rets)
    wins = arr[arr > 0]
    loses = arr[arr <= 0]
    return {
        'n': len(arr), 'win': len(arr[arr > 0]) / len(arr) * 100,
        'avg': arr.mean(), 'median': float(np.median(arr)),
        'pl': (wins.mean() / abs(loses.mean())) if len(loses) and len(wins) and loses.mean() != 0 else 0,
        'sum': arr.sum(), 'total': float(arr.sum()),
    }


def main():
    stocks = load_stocks()
    periods = {'IN': (IN_START, IN_END), 'OUT': (OUT_START, OUT_END)}
    exits = ['H5', 'H10', 'H20', 'TP10SL8', 'TP15SL10', 'TP20SL8']
    caps = [0, 100]
    results = []
    t0 = time.time()
    for ename, ef in ENTRY.items():
        for ex in exits:
            for cap in caps:
                ri = evaluate(stocks, ef, exit_rule=ex, cap_min=cap, period=periods['IN'])
                ro = evaluate(stocks, entry_fn=ef, exit_rule=ex, cap_min=cap, period=periods['OUT'])
                if not ri or not ro or ri['n'] < 50 or ro['n'] < 20:
                    continue
                results.append((ename, ex, cap, ri, ro))
    print(f'网格搜索完成, 耗时 {time.time()-t0:.1f}s, 有效组合 {len(results)}')
    # 排序：样本内收益为正、样本外也为正、交易数足够
    ok = [r for r in results if r[3]['avg'] > 0 and r[4]['avg'] > 0 and r[3]['n'] >= 100]
    ok.sort(key=lambda r: r[4]['avg'], reverse=True)
    print('=' * 100)
    print(f'样本内+样本外均为正期望的组合: {len(ok)} 个')
    print(f"{'入场':<16}{'出场':<10}{'市值':>6} | {'内笔数':>6}{'内胜率':>8}{'内均收益':>10}{'内总收益':>10} | {'外笔数':>6}{'外胜率':>8}{'外均收益':>10}{'外总收益':>10}")
    print(f"{'':<16}{'':<10}{'':>6} | {'':>6}{'':>8}{'':>10}{'':>10} | {'':>6}{'':>8}{'':>10}{'':>10}")
    print('-' * 100)
    for ename, ex, cap, ri, ro in ok[:25]:
        print(f'{ename:<16}{ex:<10}{cap:>6} | {ri["n"]:>6}{ri["win"]:>7.1f}%{ri["avg"]:>9.2f}%{ri["total"]:>10.0f} | '
              f'{ro["n"]:>6}{ro["win"]:>7.1f}%{ro["avg"]:>9.2f}%{ro["total"]:.0f}')
    print('-' * 100)
    if not ok:
        print('未找到样本内外均正期望的组合——说明这些简单信号在当前市场无稳定优势。')


if __name__ == '__main__':
    main()
