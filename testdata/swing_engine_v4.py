"""摘桃子 v4：真实行业板块 + 四项优化。
优化1: 用 stock-industry.json 的107个真实行业（v1-v3都没有真行业数据）
优化2: ATR动态止损（高波动股给宽止损，避免被洗；低波动股紧止损）
优化3: 回踩买入（板块启动后等个股回踩5日线，不追高）
优化4: 大盘过滤（全市场等权指数在MA60下方时空仓）
出场5: 追踪止盈用收盘价判断（v3盘中太敏感）+ 盘中止损兜底
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005
MAX_HOLD = 60


def sma(a, p):
    out = np.full(len(a), np.nan)
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def atr(h, l, c, p=14):
    tr = np.maximum(h[1:]-l[1:], np.maximum(abs(h[1:]-c[:-1]), abs(l[1:]-c[:-1])))
    out = np.full(len(c), np.nan)
    if len(tr) >= p:
        out[p:] = sma(tr, p)[p-1:]
    return out


def load():
    ind = json.load(open('data/stock-industry.json', encoding='utf-8'))['industries']
    stocks = []
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars = json.load(open(fp, encoding='utf-8'))['bars']
            if len(bars) < 250:
                continue
            sym = fp.stem
            stocks.append({
                'sym': sym, 'dates': [b[0] for b in bars],
                'cl': np.array([b[2] for b in bars], float),
                'hi': np.array([b[3] for b in bars], float),
                'lo': np.array([b[4] for b in bars], float),
                'vol': np.array([b[5] for b in bars], float),
                'industry': ind.get(sym, ''),
                'etf': sym[0] in ('5', '1'),
            })
        except Exception:
            continue
    return stocks


def prepare(stocks):
    for s in stocks:
        c, v = s['cl'], s['vol']
        s['ma5'], s['ma20'], s['ma60'] = sma(c, 5), sma(c, 20), sma(c, 60)
        s['vma20'] = sma(v, 20)
        s['atr'] = atr(s['hi'], s['lo'], c)


def build_sectors(stocks):
    sectors = defaultdict(list)
    for s in stocks:
        if s['industry']:
            sectors[s['industry']].append(s)
    return sectors


def build_sector_index(sectors, dates):
    n = len(dates)
    out = {}
    for k, members in sectors.items():
        if len(members) < 5:
            continue
        d = np.zeros(n); cnt = np.zeros(n)
        for s in members:
            c = s['cl']
            L = min(len(c), n)
            r = c[1:L]/c[:L-1]-1
            v = (r > -0.11) & (r < 0.11)
            d[1:L] += np.where(v, r, 0)
            cnt[1:L] += v
        out[k] = np.cumprod(np.r_[1.0, 1+d[1:]/np.maximum(cnt[1:], 1)])
    return out


def build_market(stocks, dates):
    n = len(dates)
    d = np.zeros(n); cnt = np.zeros(n)
    di = {x: i for i, x in enumerate(dates)}
    for s in stocks:
        c = s['cl']
        for i in range(1, len(c)):
            j = di.get(s['dates'][i])
            if j is None:
                continue
            r = c[i]/c[i-1]-1
            if -0.11 < r < 0.11:
                d[j] += r
                cnt[j] += 1
    return np.cumprod(np.r_[1.0, 1+d[1:]/np.maximum(cnt[1:], 1)])


def trade_exit(s, i, sidx, sma20, hold, stop_pct, trail_pct, use_atr):
    """动态止损版出场"""
    c = s['cl']
    entry = c[i]*(1+SLIP)
    shares = 10000/entry
    cost = 10000 + max(10000*COMM, COMM_MIN)
    stop = stop_pct
    if use_atr and not np.isnan(s['atr'][i]):
        stop = -min(0.20, max(0.05, s['atr'][i]/entry*2.0))
    peak = entry
    for j in range(i+1, min(i+hold, len(c))):
        low, high = s['lo'][j], s['hi'][j]
        # 盘中止损兜底
        if low/entry - 1 <= stop:
            px = entry*(1+stop)*(1-SLIP)
            reason = 'ATR止损' if use_atr else '止损'
            break
        peak = max(peak, high)
        # 追踪止盈按收盘判断（避免盘中洗出）
        if peak > entry*1.03 and c[j]/peak - 1 <= -trail_pct:
            px = c[j]*(1-SLIP)
            reason = '追踪止盈'
            break
        if sidx[j] < sma20[j]:
            px = c[j]*(1-SLIP)
            reason = '板块转弱'
            break
    else:
        j = min(i+hold, len(c)-1)
        px = c[j]*(1-SLIP)
        reason = '到期'
    gross = shares*px
    fee = max(gross*COMM, COMM_MIN)
    stamp = 0 if s['etf'] else gross*STAMP
    return j, reason, ((gross-fee-stamp)/cost-1)*100


def find_signals(stocks, sectors, sidx, sma20, d_i, mode='breakout'):
    out = []
    for k, members in sectors.items():
        if k not in sidx or d_i < 60 or np.isnan(sma20[k][d_i]):
            continue
        idx = sidx[k]
        if not (idx[d_i]/idx[d_i-20]-1 > 0.08):
            continue
        if idx[d_i] < np.max(idx[d_i-60:d_i]):
            continue
        if idx[d_i] <= sma20[k][d_i]:
            continue
        up = sum(1 for s in members if len(s['cl'])>d_i and s['cl'][d_i]>s['cl'][d_i-1])
        if len(members) < 5 or up/len(members) < 0.65:
            continue
        for s in members:
            c, v = s['cl'], s['vol']
            if len(c) <= d_i or c[d_i] <= s['ma60'][d_i]:
                continue
            vr = v[d_i]/s['vma20'][d_i] if s['vma20'][d_i] > 0 else 0
            if mode == 'pullback':
                # 回踩买入：前几日曾站上MA20，今日回踩到MA20附近（±3%）且缩量企稳
                if not (c[d_i-3] > s['ma20'][d_i-3] and c[d_i] <= s['ma5'][d_i]
                        and abs(c[d_i]/s['ma20'][d_i]-1) < 0.03 and vr < 1.5):
                    continue
                score = s['cl'][d_i]/s['cl'][d_i-20]-1
            else:
                if c[d_i] <= s['ma20'][d_i] or vr < 1.0:
                    continue
                score = (c[d_i]/c[d_i-20]-1)*min(vr, 3)
            out.append((score, s, k))
    out.sort(key=lambda x: -x[0])
    return out


def backtest(config, stocks, sectors, sidx, sma20, mkt, mkt_ma60, dates, years):
    all_t = []
    for y in years:
        trades = []
        for d_i in range(60, len(dates)-2):
            d = dates[d_i]
            if d[:4] != y:
                continue
            if config['mkt_filter'] and not np.isnan(mkt_ma60[d_i]) and mkt[d_i] < mkt_ma60[d_i]:
                continue  # 大盘弱→空仓
            sigs = find_signals(stocks, sectors, sidx, sma20, d_i, config['mode'])
            used = set()
            for _, s, k in sigs[:10]:
                if k in used:
                    continue
                used.add(k)
                _, _, ret = trade_exit(s, d_i, sidx[k], sma20[k], config['hold'],
                                       config['stop'], config['trail'], config['atr'])
                trades.append(ret)
        all_t.append((y, trades))
    return all_t


def report(title, results):
    print(f'\n{title}')
    print('-' * 100)
    all_r = []
    for y, trades in results:
        if not trades:
            print(f'  {y}: 空仓')
            continue
        a = np.array(trades)
        w, l = a[a>0], a[a<=0]
        print(f'  {y}: {len(a):>3}笔 胜率{len(w)/len(a)*100:>5.1f}% 均{a.mean():>+6.2f}% '
              f'合计{a.sum():>+7.0f} 盈亏比{w.mean()/abs(l.mean()) if len(w) and len(l) and l.mean()!=0 else 0:.2f}')
        all_r.extend(trades)
    if all_r:
        a = np.array(all_r)
        print(f'  合计 {len(a)}笔 胜率{np.sum(a>0)/len(a)*100:.1f}% 均{a.mean():.2f}% '
              f'最好{a.max():.1f}% 最差{a.min():.1f}% 收益为正的年数'
              f'{sum(1 for y,t in results if t and np.mean(t)>0)}/{len(results)}')


def main():
    stocks = load()
    dates = sorted(set(d for s in stocks for d in s['dates']))
    prepare(stocks)
    sectors = build_sectors(stocks)
    sidx = build_sector_index(sectors, dates)
    sma20 = {k: sma(v, 20) for k, v in sidx.items() if len(v) > 0}
    mkt = build_market(stocks, dates)
    mkt_ma60 = sma(mkt, 60)
    print(f'{len(stocks)}只 {len(dates)}日 {len(sectors)}个真实行业 大盘指数已构建')
    years = ['2022','2023','2024','2025','2026']

    configs = [
        {'name':'基准: 真实行业+突破+固定止损8%+追踪8%', 'mode':'breakout','stop':-0.08,'trail':0.08,'hold':60,'atr':False,'mkt_filter':False},
        {'name':'优化A: +ATR动态止损', 'mode':'breakout','stop':-0.08,'trail':0.08,'hold':60,'atr':True,'mkt_filter':False},
        {'name':'优化B: +回踩买入', 'mode':'pullback','stop':-0.08,'trail':0.08,'hold':60,'atr':False,'mkt_filter':False},
        {'name':'优化C: +大盘过滤', 'mode':'breakout','stop':-0.08,'trail':0.08,'hold':60,'atr':False,'mkt_filter':True},
        {'name':'优化D: ATR+回踩+大盘过滤', 'mode':'pullback','stop':-0.08,'trail':0.08,'hold':60,'atr':True,'mkt_filter':True},
        {'name':'优化E: ATR+回踩+过滤+追踪12%', 'mode':'pullback','stop':-0.08,'trail':0.12,'hold':60,'atr':True,'mkt_filter':True},
        {'name':'优化F: 突破+ATR+过滤+追踪12%', 'mode':'breakout','stop':-0.08,'trail':0.12,'hold':60,'atr':True,'mkt_filter':True},
    ]
    for cfg in configs:
        results = backtest(cfg, stocks, sectors, sidx, sma20, mkt, mkt_ma60, dates, years)
        report(cfg['name'], results)

    # 今日推荐（用最佳配置）
    print('\n' + '=' * 100)
    print('今日推荐（优化C: 真实行业+突破+大盘过滤）')
    print('=' * 100)
    d_i = len(dates)-1
    sigs = find_signals(stocks, sectors, sidx, sma20, d_i)
    print(f'{dates[d_i]} 大盘{"强" if mkt[d_i]>mkt_ma60[d_i] else "弱→空仓"} 信号{len(sigs)}个')
    used = set()
    for score, s, k in sigs[:5]:
        if k in used: continue
        used.add(k)
        print(f"  {s['sym']} {k} 20日涨{(s['cl'][d_i]/s['cl'][d_i-20]-1)*100:+.1f}% "
              f"量比{s['vol'][d_i]/s['vma20'][d_i]:.1f} 现价{s['cl'][d_i]:.2f}")


if __name__ == '__main__':
    main()
