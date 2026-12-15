import subprocess, json, struct, os
class Embedder:
    def __init__(self):
        self.p=subprocess.Popen([os.path.expanduser('~/.local/bin/paseka-garden-embed'),'--model-dir',os.path.expanduser('~/.local/share/paseka/garden/e5-small')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        self.ready=json.loads(self.p.stdout.readline())
    def embed(self,texts,kind='query'):
        self.p.stdin.write((json.dumps({'kind':kind,'texts':texts})+'\n').encode()); self.p.stdin.flush()
        h=json.loads(self.p.stdout.readline()); n,d=h['count'],h['dim']
        raw=self.p.stdout.read(4*n*d); v=struct.unpack(f'<{n*d}f',raw)
        return [list(v[i*d:(i+1)*d]) for i in range(n)]
def unpack(blob,dim): return list(struct.unpack(f'<{dim}f',blob))
def cos(a,b):
    import math
    s=sum(x*y for x,y in zip(a,b)); na=math.sqrt(sum(x*x for x in a)); nb=math.sqrt(sum(x*x for x in b))
    return s/(na*nb) if na and nb else 0.0
