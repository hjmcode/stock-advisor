"""2026下半年A级买点新口径统计：
1) 只看买点次日开盘买入后的未来5个交易日，收盘价>买入成本的天数>=3 算成功（不看卖点）；
2) 股票总市值>100亿（data/stock-meta.json 当前快照）；
3) 每笔1万，买入次日开盘(滑点+0.1%,佣金万2.5最低5元)，收益按第5日收盘卖出结算
   (滑点-0.1%,佣金+印花税0.05% ETF免)。
同时输出不加市值限制的基准组便于对比。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.stdout.reconfigure(encoding='utf-8')

from stat_A_h2_2026 import analyze_off, is_a, START, END, SLIP, COMM, COMM_MIN, STAMP, AMOUNT

META = json.load(open('data/stock-meta.json', encoding='utf-8'))['stocks']


def run(cap_filter):
    rows = []
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        symbol = fp.stem
        if cap_filter and META.get(symbol, {}).get('totalCapYi', 0) <= 100:
            continue
        try:
            bars = json.load(open(fp, encoding='utf-8'))['bars']
            if len(bars) < 60:
                continue
            dates, op, cl, vol, sigs, ma20, ma60, rsi = analyze_off(bars)
            buys = [i for i, t in sigs if t == 'BUY' and START <= dates[i] <= END
                    and is_a(i, cl, ma20, ma60, rsi, vol)]
            if not buys:
                continue
            limit = 0.20 if symbol.startswith(('300', '688')) else 0.10
            is_etf = symbol[0] in ('5', '1')
            for si in buys:
                ni = si + 1
                if ni + 4 >= len(bars) or op[ni] / cl[si] - 1 >= limit - 1e-4:
                    continue  # 涨停买不进 / 不足5日观察窗口
                exec_b = op[ni] * (1 + SLIP)
                shares = AMOUNT / exec_b
                cost = AMOUNT + max(AMOUNT * COMM, COMM_MIN)
                unit_cost = cost / shares  # 含费成本价

                # 未来5个交易日(ni..ni+4)：收盘价>含费成本价 记1天正收益
                days = sum(1 for k in range(ni, ni + 5) if cl[k] > unit_cost)
                # 第5日收盘结算(参考收益)
                ex_s = cl[ni + 4] * (1 - SLIP)
                gross = shares * ex_s
                final = gross - max(gross * COMM, COMM_MIN) - (0 if is_etf else gross * STAMP)
                pnl = final - cost
                rows.append((symbol, dates[si], days, pnl >= 0, pnl))
        except Exception:
            continue
    return rows


def report(title, rows):
    print('=' * 70)
    print(f'{title}: {len(rows)} 笔')
    if not rows:
        return
    for k in (3, 4, 5):
        n = sum(1 for r in rows if r[2] >= k)
        print(f'  正收益天数>={k}: {n}/{len(rows)} = {n/len(rows)*100:.1f}%')
    wins = sum(1 for r in rows if r[3])
    total = sum(r[4] for r in rows)
    print(f'  第5日收盘结算: 盈利{wins}/{len(rows)}={wins/len(rows)*100:.1f}% | '
          f'总盈亏{total:.0f}元 | 均{total/len(rows):.0f}元/笔 | 收益率{total/(len(rows)*AMOUNT)*100:.2f}%')


def main():
    print(f'市值快照日期: {json.load(open("data/stock-meta.json",encoding="utf-8")).get("date")}')
    report('基准组: 全部A级买点(无市值限制)', run(False))
    report('目标组: A级 + 总市值>100亿', run(True))


if __name__ == '__main__':
    main()
