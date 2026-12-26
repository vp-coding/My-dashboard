"""One-off study (Dec 2023 to Dec 2026): does the trend in FII stock futures positions say
anything about Nifty over the next 5/10/20 days? Usage: python positional_study.py hist.pkl
where hist.pkl is a pickled insights.history(...) list."""
import sys, pickle, statistics as st
h = pickle.load(open(sys.argv[1], "rb"))
h = [x for x in h if x[2] is not None]
D = [x[0] for x in h]; N = [x[2] for x in h]
L = [x[1]["FII"]["fut_stk_long"] for x in h]; S = [x[1]["FII"]["fut_stk_short"] for x in h]
TOT = [x[1]["TOTAL"]["fut_stk_long"] for x in h]
n = len(h)
# expiry/rollover days: market-wide stock futures OI falls >12% in a day
exp = [False] + [TOT[i] < TOT[i-1]*0.95 for i in range(1, n)]
print("days", n, D[0], D[-1], "expiry-like days", sum(exp))
pct = [100*L[i]/(L[i]+S[i]) for i in range(n)]
dl = [0]+[0 if exp[i] else 100*(L[i]/L[i-1]-1) for i in range(1,n)]
ds = [0]+[0 if exp[i] else 100*(S[i]/S[i-1]-1) for i in range(1,n)]
dp = [0]+[0 if exp[i] else pct[i]-pct[i-1] for i in range(1,n)]
def fwd(i,k): return 100*(N[i+k]/N[i]-1) if i+k < n else None
def report(name, cond, ks=(5,10,20)):
    out=[name]
    for k in ks:
        idx=[i for i in range(25,n) if cond(i) and fwd(i,k) is not None]
        base=[fwd(i,k) for i in range(25,n) if fwd(i,k) is not None]
        if not idx: out.append(f"{k}d: n=0"); continue
        r=[fwd(i,k) for i in idx]
        # independent episodes: count signals at least k days apart
        ep=0; last=-999
        for i in idx:
            if i-last>=k: ep+=1; last=i
        out.append(f"{k}d: n={len(idx)} ep={ep} up={100*sum(x>0 for x in r)/len(r):.0f}% avg={st.mean(r):+.2f}% (base up {100*sum(x>0 for x in base)/len(base):.0f}% avg {st.mean(base):+.2f}%)")
    print(" | ".join(out))
w=5
sp=lambda i,k=w: sum(dp[i-k+1:i+1])
sl=lambda i,k=w: sum(dl[i-k+1:i+1])
ss=lambda i,k=w: sum(ds[i-k+1:i+1])
print("\n-- 5-day trend of FII stock futures long% (expiry days removed)")
report("long% up >1.3pt", lambda i: sp(i)>1.3)
report("long% down >1.3pt", lambda i: sp(i)<-1.3)
report("flat", lambda i: abs(sp(i))<=1.3)
print("\n-- longs vs shorts separately, 5-day % change")
report("longs +5%, shorts flat/down", lambda i: sl(i)>5 and ss(i)<=0)
report("shorts +5%, longs flat/down", lambda i: ss(i)>5 and sl(i)<=0)
report("both +5%", lambda i: sl(i)>5 and ss(i)>5)
report("longs cut >5%", lambda i: sl(i)<-5)
report("shorts cut >5%", lambda i: ss(i)<-5)
print("\n-- stall / reversal after a build-up (user's pattern)")
rise=lambda i: sum(dp[i-7:i-2])>1.3   # rose in the 5 days before the last 2
report("rose, then last 2 days down (reversal)", lambda i: rise(i) and dp[i]<0 and dp[i-1]<0)
report("rose, then last 2 days flat (stall)", lambda i: rise(i) and abs(dp[i])<0.3 and abs(dp[i-1])<0.3)
report("rose, still rising", lambda i: rise(i) and dp[i]>0 and dp[i-1]>0)
fall=lambda i: sum(dp[i-7:i-2])<-1.3
report("fell, then last 2 days up (reversal)", lambda i: fall(i) and dp[i]>0 and dp[i-1]>0)
report("fell, still falling", lambda i: fall(i) and dp[i]<0 and dp[i-1]<0)
print("\n-- level: long% vs its 60-day range")
def rank(i,k=60):
    win=pct[max(0,i-k):i+1]; return sum(x<=pct[i] for x in win)/len(win)
report("long% in top 20% of 60d", lambda i: i>=60 and rank(i)>=0.8)
report("long% in bottom 20% of 60d", lambda i: i>=60 and rank(i)<=0.2)
print("\n-- same-period (does it describe the past 5 days?)")
past=lambda i: 100*(N[i]/N[i-5]-1)
for nm,c in [("long% up >2",lambda i: sp(i)>1.3),("long% down >2",lambda i: sp(i)<-1.3)]:
    idx=[i for i in range(25,n) if c(i)]; print(nm, "past-5d Nifty up", f"{100*sum(past(i)>0 for i in idx)/len(idx):.0f}% n={len(idx)}")
print("\nlatest:", D[-1], "long%", round(pct[-1],1), "5d chg", round(sp(n-1),2), "longs5d", round(sl(n-1),1), "shorts5d", round(ss(n-1),1), "last days dp", [round(x,2) for x in dp[-8:]])
