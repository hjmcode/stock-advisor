"""把 final_trades.txt 转成 Markdown 表格 final_trades.md。"""
import re

src = 'testdata/final_trades.txt'
dst = 'testdata/final_trades.md'

lines = open(src, encoding='utf-8').read().splitlines()
header = ['#', '买点', '代码', '买入价', '半仓卖日', '半仓价', '半仓盈亏',
          '清仓日', '清仓价', '清仓盈亏', '天数', '总盈亏', '收益率', '类型']

rows = []
for ln in lines:
    parts = ln.split()
    if len(parts) == 14 and parts[0].isdigit():
        rows.append(parts)

with open(dst, 'w', encoding='utf-8') as f:
    f.write('# 最终定稿模型 · 完整买卖明细\n\n')
    f.write('规则：MACD金叉+回踩MA20 初筛 → 综合排序Top5 → 涨15%卖半 → 剩余第20日清仓  \n')
    f.write('每笔独立按1万元结算；滑点0.1% + 佣金万2.5(最低5元) + 印花税0.05%(卖出,ETF免)\n\n')
    f.write('| ' + ' | '.join(header) + ' |\n')
    f.write('|' + '|'.join(['---:'] + ['---:'] * 3 + ['---:'] * 6 + ['---:'] * 4) + '|\n')
    for r in rows:
        f.write('| ' + ' | '.join(r) + ' |\n')
    f.write(f'\n**合计 {len(rows)} 笔**\n')

print(f'已生成 {dst} ({len(rows)} 行)')
