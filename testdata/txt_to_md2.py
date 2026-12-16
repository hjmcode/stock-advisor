"""把 final_trades_model2.txt 转成 Markdown 表格（正则拆分粘连字段）。"""
import re

src = 'testdata/final_trades_model2.txt'
dst = 'testdata/final_trades_model2.md'
header = ['#', '买点', '代码', '买入价', '卖出日', '卖出价', '天数',
          '盈亏(元)', '收益率', 'MA20乖离', '量比', 'MACD柱']

# 买入价(2位小数)与卖出日(日期)在源文件里粘连，用正则拆开
pat = re.compile(r'^(\d+)\s+(\d{4}-\d{2}-\d{2})\s+(\d{6})\s+'
                 r'(\d+\.\d{2})(\d{4}-\d{2}-\d{2})\s+'
                 r'(\d+\.\d{2})\s+(\d+)\s+([+-]?\d+)\s+'
                 r'([+-]?\d+\.\d+%)\s+([+-]?\d+\.\d+%)\s+'
                 r'([\d.]+)\s+([+-]?[\d.]+)')

rows = []
for ln in open(src, encoding='utf-8').read().splitlines():
    m = pat.match(ln.strip())
    if m:
        rows.append(list(m.groups()))

with open(dst, 'w', encoding='utf-8') as f:
    f.write('# 第二套模型（底部放量）· 完整买卖明细\n\n')
    f.write('规则：超跌(价<MA20-8%) + 放量(量比vr20>2) + 动能转强(DIF>DEA) → 动能(dif-dea)排序Top5 → 持有30日\n')
    f.write('每笔独立按1万元结算；滑点0.1% + 佣金万2.5(最低5元) + 印花税0.05%(卖出,ETF免)\n\n')
    f.write('| ' + ' | '.join(header) + ' |\n')
    f.write('|' + '|'.join(['---:'] * len(header)) + '|\n')
    for r in rows:
        f.write('| ' + ' | '.join(r) + ' |\n')
    f.write(f'\n**合计 {len(rows)} 笔**\n')

print(f'已生成 {dst} ({len(rows)} 行)')
