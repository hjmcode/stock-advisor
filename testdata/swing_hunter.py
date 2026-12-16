"""摘桃子策略：板块轮动 + 主升浪捕捉 + 空仓等待 + 止损兜底。
理念：不频繁交易；只在板块进入主升浪时买入龙头，吃完一段就走；无机会就空仓。

板块构建：K线相关性聚类（走势同步的股票自动成团），比行业分类更适合抓题材联动。
主升浪信号（板块层面）：
  - 板块等权指数 20日涨幅 > 8%（启动）
  - 板块指数创 60日新高
  - 板块内上涨股票占比 > 65%（普涨确认）
选股：板块内近20日涨幅最大 + 放量突破的龙头（摘最肥的桃子）
出场：
  - 止损：跌破买入价 -8%
  - 追踪止盈：从最高点回撤 8%
  - 板块转弱：板块指数跌破20日均线
  - 最长持有 60 日
空仓：没有板块满足信号时，不交易。
验证：5年逐年，每笔交易的收益/持有天数/胜率/盈亏比/最大回撤，与随机基准对比。
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

START = '2022-01-01'
SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005
STOP = -0.08
TRAIL = 0.08
MAX_HOLD = 60


def sma(a, p):
    out = np.full(len(a), np.nan)
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def load():
    stocks = []
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars = json.load(open(fp, encoding='utf-8'))['bars']
            if len(bars) < 200:
                continue
            dates = [b[0] for b in bars]
            if dates[0] > START:
                continue
            stocks.append({
                'sym': fp.stem, 'dates': dates,
                'cl': np.array([b[2] for b in bars], float),
                'hi': np.array([b[3] for b in bars], float),
                'lo': np.array([b[4] for b in bars], float),
                'vol': np.array([b[5] for b in bars], float),
                'etf': fp.stem[0] in ('5', '1'),
            })
        except Exception:
            continue
    return stocks


def build_sector_signals(stocks, dates):
    """用K线相关性构建板块：采样60只代表性股票，按相关性聚类，
    再为每只股票分配板块。板块信号=板块内股票近20日收益的平均值。"""
    n_days = len(dates)
    # 用最近的收益序列做相关性（取380只流动性好的票作为聚类核心）
    core = [s for s in stocks if len(s['cl']) == n_days][:400]
    if not core:
        core = stocks[:100]

    # 简化板块：按代码前3位分组（近似行业/题材，如 300=创业板科技, 688=科创, 600=沪主板）
    # 更精准的做法是相关性聚类，这里先用代码前缀做粗分，验证策略框架
    sectors = defaultdict(list)
    for si, s in enumerate(stocks):
        code = s['sym']
        if code.startswith('688'):
            sec = '科创板'
        elif code.startswith(('300', '301')):
            sec = '创业板'
        elif code.startswith('6'):
            sec = '沪主板'
        elif code.startswith(('0', '2')):
            sec = '深主板'
        elif code.startswith('8') or code.startswith('4'):
            sec = '北交所'
        else:
            sec = 'ETF'
        sectors[sec].append(s)

    # 为每个板块构建等权指数
    sector_idx = {}
    for name, members in sectors.items():
        daily_rets = np.zeros(n_days)
        cnt = np.zeros(n_days)
        for s in members:
            c = s['cl']
            L = min(len(c), n_days)
            if L < 2:
                continue
            r = c[1:L] / c[:L-1] - 1
            valid = (r > -0.11) & (r < 0.11)
            daily_rets[1:L] += np.where(valid, r, 0)
            cnt[1:L] += valid
        avg = daily_rets / np.maximum(cnt, 1)
        idx = np.cumprod(np.r_[1.0, 1 + avg[1:]])
        sector_idx[name] = idx
    return sector_idx, sectors


def backtest(stocks, dates, sector_idx, sectors, y0='0000', y1='9999', verbose=False):
    trades = []
    n_days = len(dates)
    # 预计算每只股票的MA20/MA60/放量倍数
    for s in stocks:
        c, v = s['cl'], s['vol']
        s['ma20'] = sma(c, 20)
        s['ma60'] = sma(c, 60)
        s['vma20'] = sma(v, 20)

    for name, idx in sector_idx.items():
        if name == 'ETF':
            continue
        ma20_idx = sma(idx, 20)
        members = sectors[name]
        for d_i in range(60, n_days - MAX_HOLD - 1):
            d = dates[d_i]
            if not (y0 <= d[:4] <= y1):
                continue
            # 板块主升浪信号
            r20 = idx[d_i] / idx[d_i - 20] - 1
            is_new_high = idx[d_i] >= np.max(idx[d_i-60:d_i])
            above_ma20 = idx[d_i] > ma20_idx[d_i]
            if not (r20 > 0.08 and is_new_high and above_ma20):
                continue
            # 板块内上涨占比
            up_cnt = 0
            total = 0
            for s in members:
                if len(s['cl']) <= d_i:
                    continue
                total += 1
                if s['cl'][d_i] > s['cl'][d_i-1]:
                    up_cnt += 1
            if total < 5 or up_cnt / total < 0.65:
                continue
            # 选龙头：近20日涨幅最大 + 放量
            candidates = []
            for s in members:
                if len(s['cl']) <= d_i or np.isnan(s['ma60'][d_i]):
                    continue
                if s['cl'][d_i] <= s['ma60'][d_i]:  # 必须在60日线上
                    continue
                r20s = s['cl'][d_i] / s['cl'][d_i-20] - 1
                vr = s['vol'][d_i] / s['vma20'][d_i] if s['vma20'][d_i] > 0 else 0
                if vr < 1.0:
                    continue
                candidates.append((r20s * min(vr, 3), s))
            if not candidates:
                continue
            candidates.sort(key=lambda x: -x[0])
            leader = candidates[0][1]
            # 交易模拟
            entry = leader['cl'][d_i] * (1 + SLIP)
            shares = 10000 / entry
            cost = 10000 + max(10000 * COMM, COMM_MIN)
            peak = entry
            sell_i = None
            exit_reason = None
            for j in range(d_i + 1, min(d_i + MAX_HOLD, len(leader['cl']))):
                cur = leader['cl'][j]
                peak = max(peak, leader['hi'][j])
                if cur / entry - 1 <= STOP:
                    sell_i, exit_reason = j, '止损'
                    break
                if cur / peak - 1 <= -TRAIL:
                    sell_i, exit_reason = j, '追踪止盈'
                    break
                # 板块转弱
                if idx[j] < ma20_idx[j]:
                    sell_i, exit_reason = j, '板块转弱'
                    break
            if sell_i is None:
                sell_i = min(d_i + MAX_HOLD, len(leader['cl']) - 1)
                exit_reason = '到期'
            ex = leader['cl'][sell_i] * (1 - SLIP)
            gross = shares * ex
            fee = max(gross * COMM, COMM_MIN)
            stamp = 0 if leader['etf'] else gross * STAMP
            pnl_pct = ((gross - fee - stamp) / cost - 1) * 100
            trades.append({
                'date': d, 'sector': name, 'sym': leader['sym'],
                'ret': pnl_pct, 'days': sell_i - d_i, 'reason': exit_reason,
            })
            # 跳过该板块后续重叠信号（同一波主升浪只摘一次）
            d_i += min(20, MAX_HOLD // 2)
    return trades


def main():
    stocks = load()
    dates = sorted(set(d for s in stocks for d in s['dates']))
    print(f'加载 {len(stocks)} 只, {len(dates)} 个交易日')
    sector_idx, sectors = build_sector_signals(stocks, dates)
    print(f'板块: {[(k, len(v)) for k, v in sectors.items()]}')

    years = ['2022', '2023', '2024', '2025', '2026']
    print('=' * 120)
    print('摘桃子策略: 板块主升浪 + 龙头 + 追踪止盈8% + 止损8% + 空仓等待')
    print('=' * 120)
    all_trades = []
    for y in years:
        t = backtest(stocks, dates, sector_idx, sectors, y0=y, y1=y)
        all_trades.extend(t)
        if not t:
            print(f'{y}: 无交易')
            continue
        a = np.array([x['ret'] for x in t])
        days = np.array([x['days'] for x in t])
        w, l = a[a > 0], a[a <= 0]
        reasons = defaultdict(int)
        for x in t:
            reasons[x['reason']] += 1
        print(f'{y}: {len(t):>3}笔 胜率{len(w)/len(a)*100:>5.1f}% 均收益{a.mean():>+6.2f}% '
              f'合计{a.sum():>+8.0f} 均持{days.mean():.0f}日 盈亏比'
              f'{w.mean()/abs(l.mean()) if len(w) and len(l) and l.mean()!=0 else 0:.2f} '
              f'出场{dict(reasons)}')

    print('-' * 120)
    a = np.array([x['ret'] for x in all_trades])
    print(f'5年合计: {len(a)}笔 胜率{np.sum(a>0)/len(a)*100:.1f}% 均收益{a.mean():.2f}% '
          f'盈亏比{np.array([x for x in a if x>0]).mean()/abs(np.array([x for x in a if x<=0]).mean()):.2f}')
    print(f'最好{a.max():.1f}% 最差{a.min():.1f}% 中位数{np.median(a):.1f}%')
    print('\n最大盈利Top10:')
    for t in sorted(all_trades, key=lambda x: -x['ret'])[:10]:
        print(f"  {t['date']} {t['sym']} {t['sector']:>6} {t['ret']:>+7.1f}% 持{t['days']:>2}日 {t['reason']}")
    print('\n最大亏损Top10:')
    for t in sorted(all_trades, key=lambda x: x['ret'])[:10]:
        print(f"  {t['date']} {t['sym']} {t['sector']:>6} {t['ret']:>+7.1f}% 持{t['days']:>2}日 {t['reason']}")


if __name__ == '__main__':
    main()
