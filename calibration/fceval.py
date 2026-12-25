import sys,json,os,numpy as np; sys.path.insert(0,'code')
from data import load_obs
M=[m for m in('ncep_nbm_conus','best_match','ecmwf_ifs025','icon_seamless','gem_seamless') if all(os.path.exists(f'fc/{m}_{y}.json') for y in(2025,2026))]; print(M)
D={}
for y in(2025,2026):
    o=load_obs(y); fc={m:json.load(open(f'fc/{m}_{y}.json')) for m in M}; R=[]
    for a in fc[M[0]]:
        ix={t:i for i,t in enumerate(fc[M[0]][a]['time'])}
        for ts,v in o.get(a,{}).items():
            hr=-(-ts//3600)*3600
            if hr in ix and (hr//3600)%24 in(17,18,19,20,21,22,23,0,1,2,3,4,5): R.append((a,ix[hr],v))
    d={'w':np.array([r[2][2] for r in R]),'g':np.array([r[2][3] or r[2][2] for r in R]),'p':np.array([r[2][4]>=.01 for r in R],float),'t':np.array([r[2][0] for r in R])}
    for L,s in((0,''),(1,'_previous_day1'),(3,'_previous_day3'),(5,'_previous_day5')):
        for n,k in(('w','wind_speed_10m'),('g','wind_gusts_10m'),('p','precipitation'),('t','temperature_2m')):
            d[n,L]=np.array([[fc[m][a][k+s][i] if fc[m][a][k+s][i] is not None else np.nan for m in M] for a,i,_ in R],float)
    D[y]=d; print(y,len(R))
A,T=D[2025],D[2026]
WRITE=len(M)==5
nb=M.index('ncep_nbm_conus'); oth=[i for i in range(len(M)) if i!=nb]
import warnings; warnings.simplefilter('ignore')
sets={'old app (4-model avg)':(oth,0),'NBM':([nb],0),'NBM fixed':([nb],1),'avg fixed':(oth,1),'NBM+avg':(None,0),'NBM+avg fixed':(None,1)}
def mk(x,s): return np.nanmean(x[:,s],1) if s is not None else (x[:,nb]+np.nanmean(x[:,oth],1))/2
for L in(0,1,3,5):
    print('--',L,'days ahead')
    for n,(s,fix) in sets.items():
        o=[]
        for q in('w','g','t'):
            a,t=mk(A[q,L],s),mk(T[q,L],s); ka=~np.isnan(a)&~np.isnan(A[q]); kt=~np.isnan(t)&~np.isnan(T[q])
            c=np.polyfit(a[ka],A[q][ka],1) if fix else (1,0); e=c[0]*t+c[1]-T[q]; hi=kt&(T[q]>=15) if q=='w' else kt
            o.append(f"{q} err {np.abs(e[kt]).mean():.2f} bias {e[kt].mean():+.2f}"+(f" fit {c[0]:.2f}x{c[1]:+.1f}" if fix else ''))
            if q=='w': st=t>=12; k2=kt&(c[0]*t+c[1]>=15); o.append(f"when fcst>=15: actual {T[q][k2].mean():.1f} vs {(c[0]*t+c[1])[k2].mean():.1f} n{k2.sum()}" if k2.sum()>20 else '')
        print(f'{n:22}',' | '.join(o))
    # rain chance: logistic-free, bin by blended share of models that are wet
    def share(d): x=d['p',L]; return (np.where(np.isnan(x[:,nb]),0,x[:,nb]>=.01)*1.+np.nanmean(np.where(np.isnan(x),np.nan,x>=.01)[:,oth],1))/2
    a,t=share(A),share(T); ed=[-1,.01,.2,.4,.6,.8,.99,2]; tab=[]; pr=np.zeros(len(t))
    for lo,hi in zip(ed,ed[1:]):
        m=(a>lo)&(a<=hi); k=(t>lo)&(t<=hi)
        if m.sum()>30: tab.append((hi,round(A['p'][m].mean(),2),round(T['p'][k].mean(),2),int(k.sum()))); pr[k]=A['p'][m].mean()
    print('  share of models wet -> rain seen 2025, 2026:',tab); print('  Brier calibrated',round(((pr-T['p'])**2).mean(),4),'raw avg>=.01',round((((np.nanmean(T['p',L][:,oth],1)>=.01)-T['p'])**2).mean(),4),'climatology',round(T['p'].var(),4))

# --- calibration.json: refit on both seasons with the chosen blend
if WRITE:
    from fit import C
    sh=[0,.25,.5,.75,1]; hat=lambda x: np.column_stack([np.interp(x,sh,np.eye(5)[i]) for i in range(5)])
    J={'wind':{},'gust':{},'rainShares':sh,'rainChance':{}}
    for L in (0,1,3,5):
        for q,n in (('w','wind'),('g','gust')):
            x=np.concatenate([mk(d[q,L],None) for d in(A,T)]); y=np.concatenate([d[q] for d in(A,T)]); k=~np.isnan(x)&~np.isnan(y)
            J[n][str(L)]=[round(float(v),3) for v in np.polyfit(x[k],y[k],1)]
        tr_=np.linalg.lstsq(hat(share(A)),A['p'],rcond=None)[0]; pr=np.clip(hat(share(T))@tr_,0,1)
        rel=[(f'{lo:.0%}-{hi:.0%}',round(float(pr[m].mean()),2),round(float(T['p'][m].mean()),2),int(m.sum())) for lo,hi in((0,.1),(.1,.3),(.3,.5),(.5,.7),(.7,1.01)) for m in[(pr>=lo)&(pr<hi)] if m.sum()>30]
        print(L,'days: said vs rained in 2026',rel,'Brier',round(float(((pr-T['p'])**2).mean()),4))
        X_=np.concatenate([share(A),share(T)]); Y_=np.concatenate([A['p'],T['p']])
        J['rainChance'][str(L)]=[round(float(v),3) for v in np.maximum.accumulate(np.clip(np.linalg.lstsq(hat(X_),Y_,rcond=None)[0],0,1))]
    J['effects']={p:{n:round(max(0,-100*C[p][4+i]*(10 if n in('wind','cold') else 1)),1) for i,n in enumerate(('wind','rain','snow','cold'))} for p in('QB','WR','TE','K')}
    json.dump(J,open('calibration.json','w'),indent=1); print(json.dumps(J))
