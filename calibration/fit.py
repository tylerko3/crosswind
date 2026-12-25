import pickle,numpy as np,json
rows,base=pickle.load(open('data.pkl','rb')); POS=('QB','RB','WR','TE','K','DST')
h=lambda x,t: max(0.,x-t)
F=[('wind',lambda w:h(w['wmean'],5)),('wet',lambda w:w['wet']),('snow',lambda w:w['snow']),('cold',lambda w:h(20,w['feels']))]
def X(rs): return np.array([[1,r['home'],(r['w']-9)/9,r['wx'] is not None]+[f(r['wx']) if r['wx'] else 0 for _,f in F] for r in rs],float)
tr=[r for r in rows if r['y']<2026]; te=[r for r in rows if r['y']==2026 and r['wx']]; ot=[r for r in tr if r['wx']]
xt=X(tr); XX=np.linalg.inv(xt.T@xt); C={}
print('effect per unit, % (t-stat): wind per 10 mph over 5; all-game rain; all-game snow; per 10F below 20')
for p in POS:
    y=np.array([r['res'][p] for r in tr]); b=XX@xt.T@y; s=(y-xt@b).std(); t=b/(s*np.diag(XX)**.5); C[p]=b
    print(p,[f"{n} {100*b[4+i]*(10 if n in('wind','cold') else 1):+.0f}% ({t[4+i]:+.1f})" for i,(n,_) in enumerate(F)])
def wxp(b,rs): return X(rs)[:,4:]@b[4:]
def bins(rs,name,coef):
    print(name)
    for p in('QB','WR','TE','K','DST','RB'):
        pr=np.concatenate([wxp(coef(s)[p],[r for r in rs if r['y']==s]) for s in sorted({r['y'] for r in rs})]); y=np.concatenate([[r['res'][p] for r in rs if r['y']==s] for s in sorted({r['y'] for r in rs})])
        z=y[pr>-.02].mean(); o=[]
        for lo,hi in((-.02,9),(-.05,-.02),(-.09,-.05),(-.14,-.09),(-9,-.14)):
            m=(pr>lo)&(pr<=hi)
            if m.sum()>5: o.append(f"pred {100*pr[m].mean():+3.0f} got {100*(y[m].mean()-z):+3.0f}±{100*y[m].std()/m.sum()**.5:.0f} n{m.sum()}")
        c=np.cov(pr,y); print('  ',p,f'slope {c[0,1]/c[0,0]:.2f}',' | '.join(o))
def loso(s):
    k=[i for i,r in enumerate(tr) if r['y']!=s]; return {p:np.linalg.lstsq(xt[k],np.array([tr[i]['res'][p] for i in k]),rcond=None)[0] for p in POS}
cache={}
bins(ot,'Each season 2010-25 predicted from the others',lambda s:cache.setdefault(s,loso(s)))
bins(te,'2026, never used in fitting',lambda s:C)
json.dump({p:list(map(float,C[p][4:])) for p in POS},open('coef.json','w'))

