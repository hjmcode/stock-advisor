"""输出摘桃子最终模型(F1过滤 + Q1+Q2+Q4)的每一笔交易明细。
每笔1万元；买入=回踩日收盘价+0.1%滑点；卖出=止损-8%/追踪止盈8%/板块转弱/到期60日。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from swing_engine_v5 import (load, prepare, build_sectors, build_sector_index,
                             sma, find_signals, SLIP, COMM, COMM_MIN, STAMP)
from swing_engine_v6 import build_market, bearish


def trade_detail(s, i, sidx, sma20, hold=60):
    c = s['cl']
    entry = c[i]*(1+SLIP)
    shares = 10000/entry
    cost = 10000 + max(10000*COMM, COMM_MIN)
    peak = entry
    for j in range(i+1, min(i+hold, len(c))):
        low, high = s['lo'][j], s['hi'][j]
        if low/entry-1 <= -0.08:
            px = entry*0.92*(1-SLIP); reason='止损'; break
        peak = max(peak, high)
        if peak>entry*1.03 and c[j]/peak-1 <= -0.08:
            px = c[j]*(1-SLIP); reason='追踪止盈'; break
        if sidx[j] < sma20[j]:
            px = c[j]*(1-SLIP); reason='板块转弱'; break
    else:
        j = min(i+hold, len(c)-1); px = c[j]*(1-SLIP); reason='到期'
    gross = shares*px
    fee = max(gross*COMM, COMM_MIN)
    stamp = 0 if s['etf'] else gross*STAMP
    pnl = (gross-fee-stamp) - cost
    return {
        'buy_date': s['dates'][i], 'buy_price': entry,
        'sell_date': s['dates'][j], 'sell_price': px,
        'days': j-i, 'reason': reason,
        'pnl': pnl, 'ret': pnl/cost*100,
    }


def main():
    stocks = load()
    dates = sorted(set(d for s in stocks for d in s['dates']))
    prepare(stocks)
    sectors = build_sectors(stocks)
    sidx = build_sector_index(sectors, dates)
    sma20 = {k: sma(v, 20) for k, v in sidx.items()}
    mkt, ma120, up_ratio = build_market(stocks, dates)

    cfg = {'sector_days':2, 'rel_strength':True, 'vol_range':False,
           'max_picks':5, 'time_stop':False}
    years = ['2022','2023','2024','2025','2026']
    all_trades = []

    for y in years:
        year_trades = []
        for d_i in range(120, len(dates)-2):
            if dates[d_i][:4] != y: continue
            if bearish(mkt, ma120, up_ratio, d_i, 'F1'): continue
            sigs = find_signals(stocks, sectors, sidx, sma20, d_i, cfg)
            used = set()
            for _, s, k in sigs[:10]:
                if k in used: continue
                used.add(k)
                t = trade_detail(s, d_i, sidx[k], sma20[k])
                t['sym'] = s['sym']
                t['sector'] = k
                year_trades.append(t)
        all_trades.extend(year_trades)

        print('=' * 118)
        print(f'{y} 年: {len(year_trades)} 笔交易')
        print(f"{'买点':<12}{'代码':<8}{'行业':<10}{'买入价':>8}{'卖出日':<12}{'卖出价':>8}"
              f"{'天数':>5}{'原因':<10}{'盈亏(元)':>10}{'收益率':>9}")
        print('-' * 118)
        for t in year_trades:
            print(f"{t['buy_date']:<12}{t['sym']:<8}{t['sector']:<10}{t['buy_price']:>8.2f}"
                  f"{t['sell_date']:<12}{t['sell_price']:>8.2f}{t['days']:>5}{t['reason']:<10}"
                  f"{t['pnl']:>+10.2f}{t['ret']:>+8.2f}%")
        if year_trades:
            pnls = np.array([t['pnl'] for t in year_trades])
            print(f'  年小计: 盈亏 {pnls.sum():+.2f} 元 | 胜 {np.sum(pnls>0)}/{len(pnls)}')

    print('=' * 118)
    pnls = np.array([t['pnl'] for t in all_trades])
    print(f'5年合计 {len(all_trades)} 笔 | 总盈亏 {pnls.sum():+.2f} 元 | '
          f'胜率 {np.sum(pnls>0)/len(pnls)*100:.1f}%')
    print('\n盈利最多 Top 10:')
    for t in sorted(all_trades, key=lambda x: -x['pnl'])[:10]:
        print(f"  {t['buy_date']} {t['sym']} {t['sector']} {t['ret']:+.1f}% "
              f"({t['pnl']:+.0f}元) {t['reason']} 持{t['days']}日")
    print('\n亏损最多 Top 10:')
    for t in sorted(all_trades, key=lambda x: x['pnl'])[:10]:
        print(f"  {t['buy_date']} {t['sym']} {t['sector']} {t['ret']:+.1f}% "
              f"({t['pnl']:+.0f}元) {t['reason']} 持{t['days']}日")


if __name__ == '__main__':
    main()
