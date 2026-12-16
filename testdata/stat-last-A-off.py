"""统计关闭档最后一笔超级建议(A级)按每只1万跟单到现在的收益。
口径：买点次日开盘买入(滑点+0.1%,佣金万2.5最低5元)；出现SELL信号次日开盘卖出
(滑点-0.1%,佣金+印花税0.05%,ETF免印花税,涨跌停跳过)；未出现卖点按最新收盘价结算浮盈。
"""
import json
import sys
import urllib.request

sys.stdout.reconfigure(encoding='utf-8')

SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005
AMOUNT = 10000.0
BASE = 'http://localhost:5000/api/stock/'


def fetch(symbol):
    with urllib.request.urlopen(BASE + symbol + '?filter=off', timeout=30) as r:
        return json.load(r)


def main():
    scan = json.load(open('data/scan-result.json', encoding='utf-8'))
    off = scan['off']
    hits = [h for h in off['hits'] if h.get('grade') == 'A']
    print('关闭档扫描时间:', off.get('scannedAt'), '| A级命中:', len(hits), '只')
    print('-' * 100)

    rows = []
    for h in hits:
        sym, name, bdate = h['symbol'], h.get('name', ''), h['date']
        try:
            d = fetch(sym)
            kl, sigs = d['kline'], d['signals']
            buy_idx = [s['index'] for s in sigs if s['date'] == bdate and s['type'] == 'BUY']
            if not buy_idx:
                print(f'{sym} {name} {bdate} 买点信号未找到(可能除权重算)')
                continue
            si = buy_idx[-1]
            ni = si + 1
            if ni >= len(kl):
                print(f'{sym} {name} {bdate} 买点为最后一根, 无法次日撮合')
                continue
            limit = 0.20 if sym.startswith(('300', '688')) else 0.10
            prev_close = kl[si][1]
            open_buy = kl[ni][0]
            if open_buy / prev_close - 1 >= limit - 1e-4:
                print(f'{sym} {name} {bdate} 次日涨停买不进, 跳过')
                continue
            exec_buy = open_buy * (1 + SLIP)
            fee_buy = max(AMOUNT * COMM, COMM_MIN)
            shares = AMOUNT / exec_buy
            cost = AMOUNT + fee_buy

            sell = None
            for s in sigs:
                if s['type'] != 'SELL' or s['index'] <= si:
                    continue
                sj = s['index'] + 1
                if sj >= len(kl):
                    break
                open_sell = kl[sj][0]
                if open_sell / kl[s['index']][1] - 1 <= -(limit - 1e-4):
                    continue  # 跌停卖不出
                exec_sell = open_sell * (1 - SLIP)
                gross = shares * exec_sell
                fee_sell = max(gross * COMM, COMM_MIN)
                stamp = 0 if sym[0] in ('5', '1') else gross * STAMP
                sell = (s['date'], gross - fee_sell - stamp)
                break

            if sell:
                final, status = sell[1], '已卖@' + sell[0]
            else:
                last_close = kl[-1][1]
                final, status = shares * last_close, '持有 最新价' + str(last_close)
            pnl = final - cost
            ret = pnl / cost * 100
            rows.append((sym, name, bdate, status, pnl, ret))
        except Exception as e:
            print(f'{sym} {name} 失败: {e}')

    print(f"{'代码':<8}{'名称':<10}{'买点':<12}{'状态':<24}{'盈亏(元)':>10}{'收益率':>9}")
    print('-' * 100)
    for r in rows:
        print(f'{r[0]:<8}{r[1]:<10}{r[2]:<12}{r[3]:<24}{r[4]:>10.2f}{r[5]:>8.2f}%')
    print('-' * 100)
    wins = [r for r in rows if r[4] > 0]
    total_cost = sum(AMOUNT + max(AMOUNT * COMM, COMM_MIN) for _ in rows)
    total_pnl = sum(r[4] for r in rows)
    sold = [r for r in rows if r[3].startswith('已卖')]
    print(f'样本 {len(rows)} 只 | 胜 {len(wins)} 只 ({len(wins)/len(rows)*100:.1f}%)'
          if rows else '无样本')
    print(f'总投入 {total_cost:.2f} 元 | 总盈亏 {total_pnl:.2f} 元 | 总收益率 {total_pnl/total_cost*100:.2f}%'
          if rows else '')
    print(f'已卖出 {len(sold)} 只, 持有中 {len(rows)-len(sold)} 只 (持有按最新收盘价浮动, 未扣卖出费用)'
          if rows else '')


if __name__ == '__main__':
    main()
