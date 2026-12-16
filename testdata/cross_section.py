"""横截面选股回测：量化基金标准方法（每天全市场按因子排名，只买最极端的一小撮）。
与之前"绝对阈值"策略的本质区别：
- 绝对阈值：RSI<30 就买——所有股票同时触发，包含大量垃圾股
- 横截面：每天只看全市场排名前N%的股票——相对最优，自动适应市场状态

测试因子：
1. 短期反转：过去N日跌幅最大的（A股学术上有据的anomaly）
2. 动量：过去N日涨幅最大的
3. 量价背离：跌但缩量 / 涨但放量
4. 波动率调整收益：收益/波动率（夏普式因子）
5. 综合评分：多因子加权

持有期：3/5/10/20日；每日选股top 1%/3%/5%/10%。
成本：买入滑点0.1%+佣金万2.5最低5元；卖出滑点0.1%+佣金+印花税0.05%。
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

AMOUNT = 10000.0
SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005
START = '2025-08-01'


def sma(a, p):
    out = np.full(len(a), np.nan)
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def load():
    stocks = []
    meta = json.load(open('data/stock-meta.json', encoding='utf-8'))['stocks']
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        sym = fp.stem
        try:
            bars = [b for b in json.load(open(fp, encoding='utf-8'))['bars'] if b[0] >= START]
            if len(bars) < 60:
                continue
            stocks.append({
                'sym': sym, 'dates': [b[0] for b in bars],
                'cl': np.array([b[2] for b in bars], float),
                'hi': np.array([b[3] for b in bars], float),
                'lo': np.array([b[4] for b in bars], float),
                'vol': np.array([b[5] for b in bars], float),
                'cap': meta.get(sym, {}).get('totalCapYi', 0),
            })
        except Exception:
            continue
    return stocks


def trade_ret(s, i, hold):
    """第i日收盘信号 -> 收盘价买入(滑点) -> 第i+hold日收盘卖出"""
    if i + hold >= len(s['cl']):
        return None
    entry = s['cl'][i] * (1 + SLIP)
    shares = AMOUNT / entry
    cost = AMOUNT + max(AMOUNT * COMM, COMM_MIN)
    exitp = s['cl'][i + hold] * (1 - SLIP)
    gross = shares * exitp
    fee = max(gross * COMM, COMM_MIN)
    stamp = 0 if s['sym'][0] in ('5', '1') else gross * STAMP
    return ((gross - fee - stamp) / cost - 1) * 100


def build_factors(stocks):
    """预计算每只股票每日的因子值"""
    for s in stocks:
        cl, vol = s['cl'], s['vol']
        n = len(cl)
        r5 = np.full(n, np.nan)
        r10 = np.full(n, np.nan)
        r20 = np.full(n, np.nan)
        vol5 = np.full(n, np.nan)
        for i in range(20, n):
            r5[i] = cl[i] / cl[i-5] - 1
            r10[i] = cl[i] / cl[i-10] - 1
            r20[i] = cl[i] / cl[i-20] - 1
            vol5[i] = np.std(cl[i-19:i+1] / cl[i-20:i] - 1) * np.sqrt(252)
        s['r5'], s['r10'], s['r20'], s['vol'] = r5, r10, r20, vol5
        s['vma20'] = sma(vol, 20)
        s['vratio'] = np.divide(vol, s['vma20'], out=np.full(n, np.nan), where=s['vma20'] > 0)


def backtest(stocks, factor_name, lookback, top_pct, hold, cap_min=0, reverse=False,
             date_range=None):
    """横截面回测：每个交易日按因子值排序，买排名最前(或最后)的top_pct股票"""
    if date_range:
        d0, d1 = date_range
    else:
        d0, d1 = '0000-00-00', '9999-99-99'
    rets = []
    # 建立日期->股票列表的映射（按日期分组）
    daily = defaultdict(list)
    for s in stocks:
        for i, d in enumerate(s['dates']):
            if d0 <= d <= d1 and i >= lookback:
                daily[d].append((s, i))
    for d, items in daily.items():
        if len(items) < 20:
            continue
        vals = []
        for s, i in items:
            if cap_min > 0 and s['cap'] < cap_min:
                continue
            f = s[factor_name][i]
            if np.isnan(f):
                continue
            vals.append((f, s, i))
        if len(vals) < 20:
            continue
        vals.sort(key=lambda x: x[0], reverse=not reverse)
        n_pick = max(1, int(len(vals) * top_pct))
        for _, s, i in vals[:n_pick]:
            r = trade_ret(s, i, hold)
            if r is not None and not np.isnan(r):
                rets.append(r)
    if not rets:
        return None
    a = np.array(rets)
    w, l = a[a > 0], a[a <= 0]
    return {
        'n': len(a), 'win': len(w) / len(a) * 100, 'avg': a.mean(),
        'median': float(np.median(a)), 'total': a.sum(),
        'pl': w.mean() / abs(l.mean()) if len(w) and len(l) and l.mean() != 0 else 0,
    }


def show(title, r):
    if r:
        print(f'{title:<48} {r["n"]:>7}笔 胜率{r["win"]:>5.1f}% 均{r["avg"]:>7.2f}% '
              f'中位{r["median"]:>6.2f}% 盈亏比{r["pl"]:.2f} 合计{r["total"]:>8.0f}')


def main():
    print('加载数据...')
    stocks = load()
    print(f'{len(stocks)} 只股票')
    build_factors(stocks)
    print('因子计算完成\n')

    in_range = ('2026-07-01', '2026-10-31')
    out_range = ('2026-11-01', '2026-12-31')
    print('=' * 110)
    print('横截面因子测试（样本内 2026-07~10，样本外 2026-11~12）')
    print('=' * 110)

    configs = [
        # (因子, lookback, 反向? True=买因子最小的)
        ('r5', 5, True, '5日跌幅最大(短期反转)'),
        ('r10', 10, True, '10日跌幅最大(短期反转)'),
        ('r20', 20, True, '20日跌幅最大(中期反转)'),
        ('r20', 20, False, '20日涨幅最大(动量)'),
        ('r10', 10, False, '10日涨幅最大(动量)'),
        ('r5', 5, False, '5日涨幅最大(短期动量)'),
    ]
    for factor, lb, rev, name in configs:
        for hold in (5, 10, 20):
            for top in (0.03, 0.10):
                ri = backtest(stocks, factor, lb, top, hold, reverse=rev, date_range=in_range)
                ro = backtest(stocks, factor, lb, top, hold, reverse=rev, date_range=out_range)
                if ri and ro and ri['n'] >= 30 and ro['n'] >= 10:
                    print(f'{name:<20}持{hold:>2}日 top{top*100:>4.0f}% | '
                          f'内 {ri["n"]:>5}笔 {ri["win"]:>5.1f}% {ri["avg"]:>6.2f}% | '
                          f'外 {ro["n"]:>4}笔 {ro["win"]:>5.1f}% {ro["avg"]:>6.2f}%')

    print('\n' + '=' * 110)
    print('综合评分：反转 + 缩量确认（跌得多 + 成交量萎缩 = 抛压衰竭）')
    print('=' * 110)
    # 自定义复合因子：r10负向 + vratio缩量加分
    for s in stocks:
        n = len(s['cl'])
        score = np.full(n, np.nan)
        for i in range(20, n):
            if not np.isnan(s['r10'][i]) and not np.isnan(s['vratio'][i]):
                # r10越小越好(反转) * 量比越小越好(缩量)
                score[i] = -s['r10'][i] * (1.5 - min(s['vratio'][i], 1.5))
        s['score'] = score
    for hold in (3, 5, 10, 20):
        for top in (0.01, 0.03, 0.05):
            for cap in (0, 100):
                ri = backtest(stocks, 'score', 20, top, hold, cap_min=cap, date_range=in_range)
                ro = backtest(stocks, 'score', 20, top, hold, cap_min=cap, date_range=out_range)
                if ri and ro and ri['n'] >= 30 and ro['n'] >= 10:
                    print(f'综合 持{hold:>2}日 top{top*100:>4.1f}% 市值>{cap:>3}亿 | '
                          f'内 {ri["n"]:>5}笔 {ri["win"]:>5.1f}% {ri["avg"]:>6.2f}% | '
                          f'外 {ro["n"]:>4}笔 {ro["win"]:>5.1f}% {ro["avg"]:>6.2f}%')


if __name__ == '__main__':
    main()
