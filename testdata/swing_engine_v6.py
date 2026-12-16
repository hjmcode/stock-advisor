"""摘桃子 v6：Q1+Q2+Q4 基础上加熊市过滤器。
基础(最优Q1+Q2+Q4): 真实行业+回踩+板块连续2天+个股强于板块+每日最多5只，均+1.28%。
熊市过滤候选：
  F1: 大盘<MA120（简单）
  F2: 大盘<MA120 且 MA120下行（聪明版：确认趋势向下）
  F3: 大盘20日跌幅<-5%（急跌保护）
  F4: 大盘<MA120 且 20日跌幅<-5%
  F5: F2 + 上涨股票占比<40%（普跌确认）
目标：2022/2023亏损月被过滤，2024/2025/2026利润保留 → 5年每年为正。
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from swing_engine_v5 import (load, prepare, build_sectors, build_sector_index,
                             sma, find_signals, trade_exit, STOP, TRAIL)


def build_market(stocks, dates):
    n=len(dates); di={d:i for i,d in enumerate(dates)}
    d=np.zeros(n); cnt=np.zeros(n)
    for s in stocks:
        c=s['cl']
        for i in range(1,len(c)):
            j=di.get(s['dates'][i])
            if j is None: continue
            r=c[i]/c[i-1]-1
            if -0.11<r<0.11:
                d[j]+=r; cnt[j]+=1
    mkt=np.cumprod(np.r_[1.0,1+d[1:]/np.maximum(cnt[1:],1)])
    mkt_ma120=sma(mkt,120)
    # 上涨股票占比
    up_ratio=np.zeros(n)
    for i,d in enumerate(dates):
        up=0; tot=0
        for s in stocks[::5]:  # 采样
            try:
                j=s['dates'].index(d)
                if j>0:
                    tot+=1
                    if s['cl'][j]>s['cl'][j-1]: up+=1
            except ValueError: pass
        up_ratio[i]=up/max(tot,1)
    return mkt,mkt_ma120,up_ratio


def bearish(mkt,ma120,up_ratio,i,mode):
    if i<120: return False
    below=mkt[i]<ma120[i]
    declining=ma120[i]<ma120[i-20]
    drop20=mkt[i]/mkt[i-20]-1
    if mode=='F1': return below
    if mode=='F2': return below and declining
    if mode=='F3': return drop20 < -0.05
    if mode=='F4': return below and drop20 < -0.05
    if mode=='F5': return below and declining and up_ratio[i]<0.40
    return False


def main():
    stocks=load(); dates=sorted(set(d for s in stocks for d in s['dates']))
    prepare(stocks); sectors=build_sectors(stocks)
    sidx=build_sector_index(sectors,dates)
    sma20={k:sma(v,20) for k,v in sidx.items()}
    mkt,ma120,up_ratio=build_market(stocks,dates)
    print(f'{len(stocks)}只 {len(sectors)}行业 {len(dates)}日')
    print('大盘状态统计:')
    for mode in ['F1','F2','F3','F4','F5']:
        cnt=sum(1 for i in range(120,len(dates)) if bearish(mkt,ma120,up_ratio,i,mode))
        print(f'  {mode}: {cnt}/{len(dates)-120} 天 ({cnt/(len(dates)-120)*100:.0f}%)')

    cfg={'sector_days':2,'rel_strength':True,'vol_range':False,'max_picks':5,'time_stop':False}
    years=['2022','2023','2024','2025','2026']

    for mode in [None,'F1','F2','F3','F4','F5']:
        print('\n' + '='*100)
        print(f'熊市过滤: {mode or "无(基准)"}')
        results=[]
        for y in years:
            trades=[]
            for d_i in range(120,len(dates)-2):
                if dates[d_i][:4]!=y: continue
                if mode and bearish(mkt,ma120,up_ratio,d_i,mode): continue
                sigs=find_signals(stocks,sectors,sidx,sma20,d_i,cfg)
                used=set()
                for _,s,k in sigs[:10]:
                    if k in used: continue
                    used.add(k)
                    trades.append(trade_exit(s,d_i,sidx[k],sma20[k],
                        {'time_stop':False}))
            results.append((y,trades))
            if trades:
                a=np.array(trades)
                print(f'  {y}: {len(a):>3}笔 胜率{np.sum(a>0)/len(a)*100:>5.1f}% '
                      f'均{a.mean():>+6.2f}% 合计{a.sum():>+7.0f}')
            else:
                print(f'  {y}: 空仓')
        allr=[x for _,t in results for x in t]
        if allr:
            a=np.array(allr)
            print(f'  ── 合计{len(a)}笔 均{a.mean():.3f}% 正年{sum(1 for y,t in results if t and np.mean(t)>0)}/5')


if __name__=='__main__': main()
