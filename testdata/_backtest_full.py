"""Top2 无脑跟回测：股价>300不买；>50买1手，否则≤5000按整手；不限总金额。"""
import sys, json
import numpy as np
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import load_matrix, calc_indicators, build_primitives, SLIP, COMM, COMM_MIN, STAMP
from two_stage import rank_factor

TOPK = 2
PRICE_CAP = 300.0
HOLD = {1: 20, 2: 30}
TP = {1: 0.15, 2: 0.0}
YEARS = ['2021', '2022', '2023', '2024', '2025', '2026']


def shares_for(cp):
    e = cp * (1 + SLIP)
    if e > 50:
        return 100
    return max(100, int(5000.0 / e / 100.0) * 100)


def sell_proceeds(sh, px, is_etf):
    gross = sh * px * (1 - SLIP)
    return gross - max(gross * COMM, COMM_MIN) - (0.0 if is_etf else gross * STAMP)


def backtest(model, dates, close, high, etf, signal, D):
    hold, tp = HOLD[model], TP[model]
    positions, trades, daily_mv = [], [], np.zeros(D)
    for gi in range(D):
        rem = []
        for p in positions:
            si = p['si']
            px = close[gi, si]
            if np.isnan(px):
                if gi >= p['bi'] + hold:
                    pr = sell_proceeds(p['shares'], p['last'], etf[si])
                    p['exit'] = (dates[gi], p['last'], pr - p['cost'], gi - p['bi']); trades.append(p)
                else:
                    rem.append(p)
                continue
            p['last'] = px
            if (tp > 0 and not p['tp_done'] and not np.isnan(high[gi, si])
                    and high[gi, si] >= p['entry'] * (1 + tp)):
                lots = int(round(p['shares'] / 100.0))
                tppx = p['entry'] * (1 + tp)
                if lots <= 1:
                    pr = sell_proceeds(p['shares'], tppx, etf[si])
                    p['exit'] = (dates[gi], tppx, pr - p['cost'], gi - p['bi'])
                    p['tp_full'] = True; trades.append(p); continue
                sh = ((lots + 1) // 2) * 100.0
                frac = sh / p['shares']
                pr = sell_proceeds(sh, tppx, etf[si])
                p['partial'] = (dates[gi], tppx, pr - p['cost'] * frac, sh)
                p['cost'] -= p['cost'] * frac; p['shares'] -= sh; p['tp_done'] = True
            if gi >= p['bi'] + hold:
                pr = sell_proceeds(p['shares'], px, etf[si])
                p['exit'] = (dates[gi], px, pr - p['cost'], gi - p['bi']); trades.append(p)
            else:
                rem.append(p)
        positions = rem
        held = {p['sym'] for p in positions}
        for pk in signal[gi]:
            sym, si = pk['sym'], pk['si']
            if sym in held or np.isnan(close[gi, si]) or gi >= D - 1 or close[gi, si] > PRICE_CAP:
                continue
            sh = shares_for(close[gi, si])
            entry = close[gi, si] * (1 + SLIP)
            amount = sh * entry
            cost = amount + max(amount * COMM, COMM_MIN)
            positions.append(dict(bi=gi, si=si, sym=sym, name=pk.get('name', ''),
                entry=entry, shares=sh, cost=cost, amount=amount, last=entry,
                is_etf=bool(etf[si]),
                partial=None, tp_done=False, tp_full=False, exit=None))
        daily_mv[gi] = sum(pp['shares'] * pp['last'] for pp in positions)
    return trades, positions, daily_mv


def pnl_of(p):
    part = p['partial'][2] if p['partial'] else 0.0
    ex = p['exit'][2] if p['exit'] else 0.0
    # 浮动盈亏与页面一致：按现价卖出净所得 - 成本（扣滑点+佣金+印花税）
    cur = 0.0 if p['exit'] else sell_proceeds(p['shares'], p['last'], p.get('is_etf', False)) - p['cost']
    return part + ex + cur


def export_details(path, model, trades, positions, dates):
    allp = sorted(trades + positions, key=lambda p: (p['bi'], p['sym']))
    with open(path, 'w', encoding='utf-8') as f:
        f.write('模型%d 明细（Top2 无脑跟 / 股价>300不买 / >50买1手，否则≤5000按整手 / 不限金额）\n' % model)
        f.write('买点 代码 名称 股数 买入金额 买入价 半仓卖日 半仓股数 半仓盈亏 清仓日 清仓价 清仓盈亏 天数 总盈亏 收益率 类型\n')
        for p in allp:
            part, ex = p['partial'], p['exit']
            ppl = part[2] if part else 0.0
            exl = ex[2] if ex else 0.0
            cur = 0.0 if ex else sell_proceeds(p['shares'], p['last'], p.get('is_etf', False)) - p['cost']
            total = ppl + exl + cur
            pd_ = part[0] if part else '-'
            psh = int(part[3]) if part else '-'
            exd = ex[0] if ex else ('还需' + str(HOLD[model] - (len(dates) - 1 - p['bi'])) + '日')
            expx = ('%.2f' % ex[1]) if ex else ('%.2f' % p['last'])
            days = ex[3] if ex else (len(dates) - 1 - p['bi'])
            typ = ('止盈清仓(1手)' if p.get('tp_full') else
                   ('分批+持有' if ex and part else '持有到期' if ex else
                    '分批+持有中' if part else '持有中'))
            f.write('%s %s %s %d %d %.2f %s %s %+.0f %s %s %+.0f %d %+.0f %+.2f%% %s\n' % (
                dates[p['bi']], p['sym'], p['name'], int(p['shares']), int(p['amount']),
                p['entry'], pd_, psh, ppl, exd, expx, exl, days, total,
                total / p['cost'] * 100 if p['cost'] else 0, typ))
    return allp


def main():
    dates, close, high, low, etf, syms = load_matrix()
    D, N = close.shape
    name_map = {}
    try:
        for n in json.load(open('data/stock-list.json', encoding='utf-8')):
            if 'symbol' in n:
                name_map[n['symbol']] = n.get('name', '')
    except Exception:
        pass
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    bias = close / ma20 - 1

    volarr = np.full((D, N), np.nan, np.float32)
    for si, s in enumerate(syms):
        try:
            bars = json.load(open(Path('data/kline-cache') / (s + '.json'), encoding='utf-8'))['bars']
            dm = {b[0]: i for i, b in enumerate(bars)}
            for gi, d in enumerate(dates):
                li = dm.get(d)
                if li is not None:
                    volarr[gi, si] = bars[li][5]
        except Exception:
            pass
    vsum = np.full((D, N), np.nan, np.float32)
    for i in range(20, D):
        vsum[i] = np.nansum(volarr[i - 20:i], axis=0)
    denom = vsum / 20.0
    vr = np.where(denom > 0, volarr / np.where(denom > 0, denom, 1.0), np.nan)

    m1mask = prim['MACD金叉'] & prim['回踩MA20']
    m2mask = (bias < -0.08) & (vr > 2.0) & (dif > dea)
    capped = close > PRICE_CAP
    m1mask = m1mask & ~capped
    m2mask = m2mask & ~capped

    def is_st(si):
        nm = name_map.get(syms[si], '')
        return 'ST' in nm.upper()

    signal = {1: [[] for _ in range(D)], 2: [[] for _ in range(D)]}
    for gi in range(D):
        idx1 = np.where(m1mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
        if len(idx1):
            for si in idx1[np.argsort(-rank[gi, idx1])[:TOPK]]:
                if is_st(si):
                    continue
                signal[1][gi].append(dict(sym=syms[si], si=int(si), name=name_map.get(syms[si], '')))
        idx2 = np.where(m2mask[gi] & ~np.isnan(close[gi]))[0]
        if len(idx2):
            hist = dif[gi, idx2] - dea[gi, idx2]
            for si in idx2[np.argsort(-hist)[:TOPK]]:
                if is_st(si):
                    continue
                signal[2][gi].append(dict(sym=syms[si], si=int(si), name=name_map.get(syms[si], '')))

    mvs, allps = {}, {}
    for model in (1, 2):
        trades, positions, daily_mv = backtest(model, dates, close, high, etf, signal[model], D)
        mvs[model] = daily_mv
        allp = export_details('testdata/backtest_top2_model%d.txt' % model, model, trades, positions, dates)
        allps[model] = allp
        print('\n' + '=' * 92)
        print('模型%d：累计%d笔（股价>300不买）' % (model, len(allp)))
        print('%-6s %7s %11s %13s %12s %7s' % ('年份', '笔数', '当年盈亏', '最大持仓金额', '年末持仓市值', '胜率'))
        for y in YEARS:
            ymask = np.array([d[:4] == y for d in dates])
            if not ymask.any():
                continue
            yp = [p for p in allp if dates[p['bi']][:4] == y]
            pl = sum(pnl_of(p) for p in yp)
            win = sum(1 for p in yp if pnl_of(p) > 0)
            maxmv = daily_mv[ymask].max()
            endmv = daily_mv[np.where(ymask)[0][-1]]
            print('%-6s %7d %+11.0f %13.0f %12.0f %6s' % (
                y, len(yp), pl, maxmv, endmv,
                ('%.1f%%' % (win / len(yp) * 100)) if yp else '-'))
        print('  合计 %d笔 总盈亏 %+.0f 元' % (len(allp), sum(pnl_of(p) for p in allp)))

    # ===== 两模型合并汇总 =====
    merged_mv = mvs[1] + mvs[2]  # 同日持仓市值相加
    print('\n' + '#' * 92)
    print('两模型合并（同日持仓相加取峰值）')
    print('%-6s %7s %11s %13s %12s' % ('年份', '笔数', '当年盈亏', '当年最大持仓', '年末持仓市值'))
    print('-' * 92)
    for y in YEARS:
        ymask = np.array([d[:4] == y for d in dates])
        if not ymask.any():
            continue
        pl = 0.0; cnt = 0
        for model in (1, 2):
            for p in allps[model]:
                if dates[p['bi']][:4] == y:
                    pl += pnl_of(p); cnt += 1
        print('%-6s %7d %+11.0f %13.0f %12.0f' % (
            y, cnt, pl, merged_mv[ymask].max(), merged_mv[np.where(ymask)[0][-1]]))
    print('-' * 92)
    print('\n明细: testdata/backtest_top2_model1.txt / backtest_top2_model2.txt')


if __name__ == '__main__':
    main()
