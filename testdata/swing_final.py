"""摘桃子最终版：修复日期对齐bug（各股票K线起点不同，之前用数组下标当全局日期是错的）。
最终模型: 真实行业 + 板块连续2天主升浪 + 个股强于板块 + 回踩5日线 + 每日最多5只
          + F1大盘过滤(指数<MA120空仓) + 止损-8%/追踪止盈8%/板块转弱/持60日
输出: 5年全部交易明细(按日期对齐) + 逐年统计 + 今日推荐。
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

SLIP=0.001; COMM=0.00025; COMM_MIN=5.0; STAMP=0.0005
STOP=-0.08; TRAIL=0.08; MAX_HOLD=60


def sma(a,p):
    out=np.full(len(a),np.nan); c=np.cumsum(a)
    out[p-1:]=(c[p-1:]-np.concatenate(([0.0],c[:-p])))/p
    return out


def load():
    ind=json.load(open('data/stock-industry.json',encoding='utf-8'))['industries']
    stocks=[]
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars=json.load(open(fp,encoding='utf-8'))['bars']
            if len(bars)<250: continue
            sym=fp.stem
            s={'sym':sym,'dates':[b[0] for b in bars],
               'cl':np.array([b[2] for b in bars],float),
               'hi':np.array([b[3] for b in bars],float),
               'lo':np.array([b[4] for b in bars],float),
               'vol':np.array([b[5] for b in bars],float),
               'industry':ind.get(sym,''),'etf':sym[0] in ('5','1')}
            s['dmap']={d:i for i,d in enumerate(s['dates'])}  # 关键修复
            c,v=s['cl'],s['vol']
            s['ma5'],s['ma20'],s['ma60']=sma(c,5),sma(c,20),sma(c,60)
            s['vma20']=sma(v,20)
            stocks.append(s)
        except Exception: continue
    return stocks


def build_sectors(stocks):
    sec=defaultdict(list)
    for s in stocks:
        if s['industry']: sec[s['industry']].append(s)
    return sec


def build_sector_index(sectors,dates):
    """板块指数按全局日期对齐：取每天有数据的成员收益等权平均"""
    n=len(dates); out={}
    for k,members in sectors.items():
        if len(members)<5: continue
        d=np.zeros(n); cnt=np.zeros(n)
        for s in members:
            c=s['cl']; dm=s['dmap']
            for gi,date in enumerate(dates):
                li=dm.get(date)
                if li is None or li==0: continue
                r=c[li]/c[li-1]-1
                if -0.11<r<0.11:
                    d[gi]+=r; cnt[gi]+=1
        out[k]=np.cumprod(np.r_[1.0,1+d[1:]/np.maximum(cnt[1:],1)])
    return out


def build_market(stocks,dates):
    n=len(dates); d=np.zeros(n); cnt=np.zeros(n)
    for s in stocks:
        c=s['cl']; dm=s['dmap']
        for gi,date in enumerate(dates):
            li=dm.get(date)
            if li is None or li==0: continue
            r=c[li]/c[li-1]-1
            if -0.11<r<0.11:
                d[gi]+=r; cnt[gi]+=1
    return np.cumprod(np.r_[1.0,1+d[1:]/np.maximum(cnt[1:],1)])


def sector_active(idx,ma20,gi,days=2):
    if gi<60 or np.isnan(ma20[gi]): return False
    for g in range(gi-days+1,gi+1):
        if g<60 or not (idx[g]/idx[g-20]-1>0.08): return False
        if idx[g]<np.max(idx[g-60:g]): return False
        if idx[g]<=ma20[g]: return False
    return True


def trade(s,li,sidx,sma20_arr,dates):
    """li=股票本地下标; sidx/sma20_arr是全局日期数组，按日期换算"""
    c=s['cl']; dm=s['dmap']; date=s['dates'][li]
    gi=dates.index(date)
    entry=c[li]*(1+SLIP)
    shares=10000/entry
    cost=10000+max(10000*COMM,COMM_MIN)
    peak=entry
    for gj in range(gi+1,min(gi+MAX_HOLD,len(dates))):
        j=dm.get(dates[gj])
        if j is None: continue
        low,high=s['lo'][j],s['hi'][j]
        if low/entry-1<=STOP:
            px=entry*(1+STOP)*(1-SLIP); reason='止损'; break
        peak=max(peak,high)
        if peak>entry*1.03 and c[j]/peak-1<=-TRAIL:
            px=c[j]*(1-SLIP); reason='追踪止盈'; break
        if sidx[gj]<sma20_arr[gj]:
            px=c[j]*(1-SLIP); reason='板块转弱'; break
    else:
        gj=min(gi+MAX_HOLD,len(dates)-1)
        j=dm.get(dates[gj],li)
        px=c[j]*(1-SLIP); reason='到期'
    gross=shares*px
    fee=max(gross*COMM,COMM_MIN)
    stamp=0 if s['etf'] else gross*STAMP
    pnl=(gross-fee-stamp)-cost
    return {'buy':date,'sym':s['sym'],'sector':s['industry'],
            'bp':entry,'sell':dates[gj],'sp':px,'days':gj-gi,
            'reason':reason,'pnl':pnl,'ret':pnl/cost*100}


def find_signals(stocks,sectors,sidx,sma20,gi,dates):
    out=[]
    date=dates[gi]
    for k,members in sectors.items():
        if k not in sidx or not sector_active(sidx[k],sma20[k],gi,2): continue
        # 板块内当天上涨占比（按日期对齐）
        ups=tot=0
        for s in members:
            li=s['dmap'].get(date)
            if li and li>0:
                tot+=1
                if s['cl'][li]>s['cl'][li-1]: ups+=1
        if tot<5 or ups/tot<0.65: continue
        sec_r=sidx[k][gi]/sidx[k][gi-20]-1
        for s in members:
            li=s['dmap'].get(date)
            if li is None or li<60: continue
            c,v=s['cl'],s['vol']
            if c[li]<=s['ma60'][li]: continue
            vr=v[li]/s['vma20'][li] if s['vma20'][li]>0 else 0
            if not (c[li-3]>s['ma20'][li-3] and c[li]<=s['ma5'][li]
                    and abs(c[li]/s['ma20'][li]-1)<0.03): continue
            r20=c[li]/c[li-20]-1
            if r20<=sec_r: continue  # 个股强于板块
            out.append((r20*min(vr,3),s,li))
    out.sort(key=lambda x:-x[0])
    return out[:5]


def main():
    stocks=load()
    dates=sorted(set(d for s in stocks for d in s['dates']))
    print(f'{len(stocks)}只 {len(dates)}日')
    sectors=build_sectors(stocks)
    sidx=build_sector_index(sectors,dates)
    sma20={k:sma(v,20) for k,v in sidx.items()}
    mkt=build_market(stocks,dates)
    ma120=sma(mkt,120)
    print(f'{len(sectors)}行业, 指数构建完成')

    years=['2022','2023','2024','2025','2026']
    all_t=[]
    for y in years:
        trades=[]
        for gi in range(120,len(dates)-2):
            if dates[gi][:4]!=y: continue
            if np.isnan(ma120[gi]) or mkt[gi]<ma120[gi]: continue  # F1过滤
            for _,s,li in find_signals(stocks,sectors,sidx,sma20,gi,dates):
                trades.append(trade(s,li,sidx[s['industry']],sma20[s['industry']],dates))
                break  # 每日只买1只（最强信号）
        all_t.extend(trades)
        print('='*115)
        print(f'{y}: {len(trades)}笔')
        for t in trades:
            print(f"  {t['buy']} {t['sym']} {t['sector']:<8} 买{t['bp']:>8.2f} → "
                  f"卖{t['sell']} {t['sp']:>8.2f} 持{t['days']:>2}日 {t['reason']:<8} "
                  f"{t['pnl']:>+9.2f}元 ({t['ret']:+.2f}%)")
        if trades:
            p=np.array([t['pnl'] for t in trades])
            print(f'  小计: {p.sum():+.2f}元 胜率{np.sum(p>0)/len(p)*100:.0f}%')
    print('='*115)
    p=np.array([t['pnl'] for t in all_t])
    print(f'合计{len(all_t)}笔 总{p.sum():+.2f}元 胜率{np.sum(p>0)/len(p)*100:.1f}%')

    # 今日推荐
    gi=len(dates)-1
    bearish=np.isnan(ma120[gi]) or mkt[gi]<ma120[gi]
    print('\n'+'='*115)
    print(f'今日 {dates[gi]} 大盘{"弱→空仓" if bearish else "强"}')
    if not bearish:
        sigs=find_signals(stocks,sectors,sidx,sma20,gi,dates)
        for _,s,li in sigs[:5]:
            print(f"  推荐 {s['sym']} {s['industry']} 现价{s['cl'][li]:.2f}")


if __name__=='__main__': main()
