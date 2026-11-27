import sys,re
def parse(p):
    out={};cur=None
    for l in open(p):
        m=re.match(r'^([0-9a-f]+)-([0-9a-f]+) (\S+) \S+ \S+ \S+\s*(.*)$',l)
        if m:
            cur=(m[1],m[4] or '[anon]'); out[cur]={'size':(int(m[2],16)-int(m[1],16))//1024,'name':m[4] or '[anon]'}
        elif cur and l.startswith('Rss:'): out[cur]['rss']=int(l.split()[1])
    return out
a,b=parse(sys.argv[1]),parse(sys.argv[2])
def agg(d):
    g={}
    for k,v in d.items():
        n=v['name'];n='[anon]' if n=='' else n
        key=n if not n.startswith('/') else ('model' if 'model' in n else ('sqlite' if 'sqlite' in n or 'shm' in n else 'binary/other file'))
        if n=='[anon]': key='anon <128K' if v['size']<128 else 'anon >=128K (mmap chunks)'
        g.setdefault(key,[0,0,0]); g[key][0]+=v.get('rss',0); g[key][1]+=v['size']; g[key][2]+=1
    return g
ga,gb=agg(a),agg(b)
for k in sorted(set(ga)|set(gb)):
    x=ga.get(k,[0,0,0]);y=gb.get(k,[0,0,0])
    print(f"{k:28} rss {x[0]:7}->{y[0]:7} ({y[0]-x[0]:+6}) kB  vsize {x[1]:8}->{y[1]:8} kB  maps {x[2]}->{y[2]}")
