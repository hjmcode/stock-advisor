"""第二套模型定稿：底部放量(超跌<-8%+量比vr20>2+DIF>DEA) → 动能排序Top5 → 持有30日。
输出：完整买卖明细 + 今日推荐 + 净值统计。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, SLIP, COMM, COMM_MIN, STAMP

CAP = 100000
TOPK = 5
HOLD = 30
YEARS = ['2022','2023','2024','2025','2026']
bias20 = None
vr20 = None


def sell(sh, px, si, etf):
    gross = sh*px*(1-SLIP)
    fee = max(gross*COMM, COMM_MIN)
    return gross - fee - (0.0 if etf[si] else gross*STAMP)


def backtest(dates, close, high, low, vol, etf, syms, mask, rank, ma20, dif, dea):
    D,N=close.shape
    start=next(i for i,d in enumerate(dates) if d[:4]=='2022')
    cash=float(CAP); pos=[]; eq=[]; trades=[]
    for gi in range(start,D):
        rem=[]
        for pp in pos:
            si=pp['si']
            if np.isnan(close[gi,si]):
                if gi>=pp['bi']+HOLD:
                    pr=sell(pp['shares'],pp['last'],si,etf); cash+=pr
                    trades.append((dates[pp['bi']],dates[gi],syms[si],pp['entry'],pp['last'],
                                   gi-pp['bi'],pr-pp['cost'],(pr/pp['cost']-1)*100,
                                   pp['bias'],pp['vr'],pp['macd']))
                else: rem.append(pp)
                continue
            px=close[gi,si]
            if gi>=pp['bi']+HOLD:
                pr=sell(pp['shares'],px,si,etf); cash+=pr
                trades.append((dates[pp['bi']],dates[gi],syms[si],pp['entry'],px,
                               gi-pp['bi'],pr-pp['cost'],(pr/pp['cost']-1)*100,
                               pp['bias'],pp['vr'],pp['macd']))
            else: rem.append(pp)
        pos=rem
        slots=TOPK-len(pos)
        if slots>0 and gi<D-1 and cash>=10000:
            idx=np.where(mask[gi]&~np.isnan(rank[gi])&~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi,idx])[:slots]]:
                    if cash<10000: break
                    si_=int(si_)
                    entry=close[gi,si_]*(1+SLIP)
                    cost=10000+max(10000*COMM,COMM_MIN)
                    cash-=cost
                    pos.append(dict(bi=gi,si=si_,shares=10000/entry,cost=cost,entry=entry,
                                    last=entry,bias=bias20[gi,si_],vr=vr20[gi,si_],
                                    macd=dif[gi,si_]-dea[gi,si_]))
        eq.append(cash+sum(pp['shares']*close[gi,pp['si']] for pp in pos
                           if not np.isnan(close[gi,pp['si']])))
    return trades,np.array(eq)


def export(trades):
    path='testdata/final_trades_model2.txt'
    hdr=(f"{'#':<5}{'买点':<12}{'代码':<9}{'买入价':>9}{'卖出日':<12}{'卖出价':>9}"
         f"{'天数':>5}{'盈亏(元)':>11}{'收益率':>9}{'MA20乖离':>10}{'量比':>7}{'MACD柱':>9}")
    with open(path,'w',encoding='utf-8') as f:
        f.write('第二套模型 完整买卖明细\n')
        f.write('规则: 超跌<-8% + 量比vr20>2 + DIF>DEA → 动能(dif-dea)Top5 → 持有30日\n')
        f.write('每笔独立1万元；成本: 滑点0.1%+佣金万2.5(最低5元)+印花税0.05%(ETF免)\n')
        f.write('='*len(hdr.encode('gbk'))+'\n'+hdr+'\n'+'-'*len(hdr.encode('gbk'))+'\n')
        tot=0
        for n,t in enumerate(trades,1):
            tot+=t[6]
            f.write(f"{n:<5}{t[0]:<12}{t[2]:<9}{t[3]:>9.2f}{t[1]:<12}{t[4]:>9.2f}"
                    f"{t[5]:>5}{t[6]:>+11.0f}{t[7]:>+8.1f}%{t[8]*100:>+9.1f}%{t[9]:>7.2f}{t[10]:>9.4f}\n")
        win=sum(1 for t in trades if t[6]>0)/len(trades)*100
        f.write('='*len(hdr.encode('gbk'))+'\n')
        f.write(f'合计 {len(trades)}笔 总盈亏{tot:+.0f}元 胜率{win:.1f}%\n')
    return path,tot,sum(1 for t in trades if t[6]>0)/len(trades)*100


def recommend(dates,close,ma20,vol,dif,dea,syms,mask,rank,topk=5):
    gi=len(dates)-1
    idx=np.where(mask[gi]&~np.isnan(rank[gi])&~np.isnan(close[gi]))[0]
    print(f'\n今日推荐(第二套) {dates[gi]}')
    if len(idx)==0:
        print('  今日无底部放量信号 → 空仓'); return
    top=idx[np.argsort(-rank[gi,idx])[:topk]]
    print(f'  初筛{len(idx)}只，取动能排序Top{len(top)}')
    for k,si in enumerate(top,1):
        print(f"  {k}. {syms[si]} 现价{close[gi,si]:.2f} MA20乖离{(close[gi,si]/ma20[gi,si]-1)*100:+.1f}% "
              f"量比{vol[gi,si]/np.nanmean(vol[gi-20:gi,si]):.2f} MACD柱{dif[gi,si]-dea[gi,si]:.4f}")


def main():
    print('加载数据...')
    dates,close,high,low,vol,etf,syms=load_matrix_with_vol()
    ma5,ma10,ma20,dif,dea=calc_indicators(close)
    D,N=close.shape
    def vma(n):
        out=np.full_like(vol,np.nan)
        for i in range(n,D): out[i]=np.nanmean(vol[i-n:i],axis=0)
        return out
    global bias20, vr20
    vr20=vol/vma(20)
    bias20=close/ma20-1
    mask=(bias20<-0.08)&(vr20>2.0)&(dif>dea)
    rank=dif-dea

    trades,eq=backtest(dates,close,high,low,vol,etf,syms,mask,rank,ma20,dif,dea)
    path,tot,win=export(trades)
    print(f'明细已导出:{path} ({len(trades)}笔 总盈亏{tot:+.0f}元 胜率{win:.1f}%)')

    rets=np.diff(eq)/eq[:-1]
    sharpe=rets.mean()/(rets.std()+1e-9)*np.sqrt(252)
    mdd=(eq/np.maximum.accumulate(eq)-1).min()
    print(f'\n净值: 10万→{eq[-1]:,.0f}元 收益{eq[-1]/CAP-1:+.1%} 夏普{sharpe:.2f} 回撤{mdd*100:.1f}%')
    start=next(i for i,d in enumerate(dates) if d[:4]=='2022')
    ds=dates[start:]
    print('年度:', ' '.join(f'{y}{(eq[np.array([d[:4]==y for d in ds])][-1]/eq[np.array([d[:4]==y for d in ds])][0]-1)*100:+.1f}%'
                            for y in YEARS if np.sum([d[:4]==y for d in ds])>1))
    recommend(dates,close,ma20,vol,dif,dea,syms,mask,rank,TOPK)


if __name__=='__main__': main()
