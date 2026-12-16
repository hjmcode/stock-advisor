"""统计2026下半年全部超级建议(A级买点)按每只1万跟单的结果。
口径与主页一致：off档信号(MA5/MA20金叉 或 MACD金叉且RSI<70；卖=死叉/RSI条件，卖出不过滤)；
A级=收盘>MA60 + MA20>=MA60 + RSI<65 + 近5日均量>=前20日均量×1.4(之前20日,不含这5天)；
买点次日开盘买入(滑点+0.1%,佣金万2.5最低5元)；买点后第一个SELL次日开盘卖出
(滑点-0.1%,佣金+印花税0.05% ETF免,涨跌停跳过)；无卖点按该股最新收盘价结算浮盈。
同一股票多个A买点各算一笔独立1万。
"""
import json
import math
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')

START = '2026-07-01'
END = '2026-12-31'
SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005
AMOUNT = 10000.0
VOL_SURGE = 1.4


def sma(x, p):
    out = [math.nan] * len(x)
    s = 0.0
    for i, v in enumerate(x):
        s += v
        if i >= p:
            s -= x[i - p]
        if i >= p - 1:
            out[i] = s / p
    return out


def ema(x, span):
    k = 2.0 / (span + 1)
    e = [x[0]] * len(x)
    for i in range(1, len(x)):
        e[i] = x[i] * k + e[i - 1] * (1 - k)
    return e


def macd(x):
    n = len(x)
    dif = [math.nan] * n
    dea = [math.nan] * n
    e12, e26 = ema(x, 12), ema(x, 26)
    for i in range(25, n):
        dif[i] = e12[i] - e26[i]
    if n > 25:
        dea[25] = dif[25]
        k = 0.2
        for i in range(26, n):
            dea[i] = dif[i] * k + dea[i - 1] * (1 - k)
    return dif, dea


def rsi_wilder(x, period=14):
    n = len(x)
    out = [math.nan] * n
    ag = al = 0.0
    for i in range(1, n):
        ch = x[i] - x[i - 1]
        g, l = max(ch, 0), max(-ch, 0)
        if i <= period:
            ag += g / period
            al += l / period
            if i == period:
                out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
        else:
            ag = (ag * (period - 1) + g) / period
            al = (al * (period - 1) + l) / period
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def is_a(i, close, ma20, ma60, rsi, vol):
    if i < 24 or i >= len(close):
        return False
    if any(math.isnan(a[i]) for a in (ma20, ma60, rsi)):
        return False
    if not (close[i] > ma60[i] and ma20[i] >= ma60[i] and rsi[i] < 65):
        return False
    s5 = sum(vol[i - 4:i + 1])
    s20 = sum(vol[i - 24:i - 4])
    a5, a20 = s5 / 5, s20 / 20
    return a20 > 0 and a5 >= a20 * VOL_SURGE


def analyze_off(bars):
    dates = [b[0] for b in bars]
    op = [b[1] for b in bars]
    cl = [b[2] for b in bars]
    hi = [b[3] for b in bars]
    lo = [b[4] for b in bars]
    vol = [b[5] for b in bars]
    ma5, ma20, ma60 = sma(cl, 5), sma(cl, 20), sma(cl, 60)
    rsi = rsi_wilder(cl)
    dif, dea = macd(cl)
    signals = []
    for i in range(1, len(bars)):
        if math.isnan(ma20[i - 1]) or math.isnan(dea[i - 1]):
            continue
        gold = (ma5[i - 1] <= ma20[i - 1] and ma5[i] > ma20[i]) or \
               (dif[i - 1] <= dea[i - 1] and dif[i] > dea[i] and rsi[i] < 70)
        dead = (ma5[i - 1] >= ma20[i - 1] and ma5[i] < ma20[i]) or \
               (dif[i - 1] >= dea[i - 1] and dif[i] < dea[i] and rsi[i] > 30)
        if gold:
            signals.append((i, 'BUY'))
        elif dead:
            signals.append((i, 'SELL'))
    return dates, op, cl, vol, signals, ma20, ma60, rsi


def main():
    files = sorted(Path('data/kline-cache').glob('*.json'))
    rows = []
    scanned = 0
    for fp in files:
        symbol = fp.stem
        try:
            d = json.load(open(fp, encoding='utf-8'))
            bars = d['bars']
            if len(bars) < 60:
                continue
            dates, op, cl, vol, sigs, ma20, ma60, rsi, = analyze_off(bars)
            scanned += 1
            buys = [i for i, t in sigs if t == 'BUY' and START <= dates[i] <= END
                    and is_a(i, cl, ma20, ma60, rsi, vol)]
            if not buys:
                continue
            limit = 0.20 if symbol.startswith(('300', '688')) else 0.10
            is_etf = symbol[0] in ('5', '1')
            for si in buys:
                ni = si + 1
                if ni >= len(bars):
                    continue  # 买点是最后一根, 无法次日撮合
                if op[ni] / cl[si] - 1 >= limit - 1e-4:
                    continue  # 涨停买不进
                exec_b = op[ni] * (1 + SLIP)
                shares = AMOUNT / exec_b
                cost = AMOUNT + max(AMOUNT * COMM, COMM_MIN)

                final = None
                sell_date = None
                for j, t in sigs:
                    if t != 'SELL' or j <= si:
                        continue
                    sj = j + 1
                    if sj >= len(bars):
                        break
                    if op[sj] / cl[j] - 1 <= -(limit - 1e-4):
                        continue  # 跌停卖不出
                    exec_s = op[sj] * (1 - SLIP)
                    gross = shares * exec_s
                    fee = max(gross * COMM, COMM_MIN)
                    stamp = 0 if is_etf else gross * STAMP
                    final = gross - fee - stamp
                    sell_date = dates[j]
                    break
                if final is None:
                    status = '持有'
                    final = shares * cl[-1]
                else:
                    status = '已卖@' + sell_date
                pnl = final - cost
                rows.append((symbol, dates[si], status, pnl, pnl / cost * 100))
        except Exception:
            continue

    print(f'扫描 {scanned} 只 | 2026下半年A级买点 {len(rows)} 笔 | 每笔1万元')
    print('-' * 78)
    for r in rows[:80]:
        print(f'{r[0]:<8}{r[1]:<12}{r[2]:<22}{r[3]:>10.2f}{r[4]:>9.2f}%')
    if len(rows) > 80:
        print(f'... 其余 {len(rows) - 80} 笔略')
    print('-' * 78)
    if not rows:
        return
    wins = [r for r in rows if r[3] > 0]
    sold = [r for r in rows if r[2] != '持有']
    total_cost = len(rows) * (AMOUNT + max(AMOUNT * COMM, COMM_MIN))
    total_pnl = sum(r[3] for r in rows)
    print(f'胜 {len(wins)}/{len(rows)} = {len(wins)/len(rows)*100:.1f}% | 已卖 {len(sold)} 笔, 持有 {len(rows)-len(sold)} 笔')
    print(f'总投入 {total_cost:.2f} 元 | 总盈亏 {total_pnl:.2f} 元 | 收益率 {total_pnl/total_cost*100:.2f}%')
    print(f'单笔最好 {max(r[4] for r in rows):.2f}% | 最差 {min(r[4] for r in rows):.2f}% | 平均 {total_pnl/len(rows):.2f} 元')
    # 按买点月份分布
    monthly = {}
    for r in rows:
        m = r[1][:7]
        a = monthly.setdefault(m, [0, 0.0, 0])
        a[0] += 1
        a[1] += r[3]
        a[2] += 1 if r[3] > 0 else 0
    print('-' * 78)
    for m, a in sorted(monthly.items()):
        print(f'{m}: {a[0]}笔 胜率{a[2]/a[0]*100:.0f}% 盈亏{a[1]:.0f}元 均{a[1]/a[0]:.0f}元/笔')


if __name__ == '__main__':
    main()
