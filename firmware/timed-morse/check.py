import re,subprocess,random
M=dict(A='.-',B='-...',C='-.-.',D='-..',E='.',F='..-.',G='--.',H='....',I='..',J='.---',K='-.-',L='.-..',M='--',N='-.',O='---',P='.--.',Q='--.-',R='.-.',S='...',T='-',U='..-',V='...-',W='.--',X='-..-',Y='-.--',Z='--..')
M.update({str(i):'.'*i+'-'*(5-i) if i<6 and i else '' for i in range(10)}); M.update({'0':'-----','6':'-....','7':'--...','8':'---..','9':'----.','/':'-..-.','?':'..--..','.':'.-.-.-','=':'-...-'})
back={v:k for k,v in M.items()}
def run(text,sec=60,wpm=20,f=43350000,**k):
    o=subprocess.run(['./sim',text,str(sec),str(wpm),str(f)]+[f'{a}={b}' for a,b in k.items()],capture_output=True,text=True).stdout
    ev=[(m[0],int(m[1])) for m in re.findall(r' ([+-])(\d+)',o)]; r={a:int(b) for a,b in re.findall(r'(\w+)=(-?\d+)',o)}
    assert r['transmitting']==0 and r['tone']==0 and r['power']==2,o      # always off again, power put back
    assert r['onair']<=sec*1000+10 or r['result'] in (1,),(o,r)
    dot=1200//wpm; out='';sym='';prev=None
    for i in range(0,len(ev)-1,2):
        a,b=ev[i][1],ev[i+1][1]
        if prev is not None and a-prev>=2.5*dot: out+=back.get(sym,'#'); sym=''; out+=' ' if a-prev>=6.5*dot else ''
        sym+='-' if b-a>=2.5*dot else '.'; prev=b
    if sym: out+=back.get(sym,'#')
    return r,out,o
every=''.join(sorted(M))
for i in range(0,len(every),7):
    r,out,_=run(every[i:i+7]); assert out==every[i:i+7] and r['result']==0,(every[i:i+7],out,r)
r,out,o=run('SOS DE N0CALL TEST',wpm=15); assert out=='SOS DE N0CALL TEST' and r['result']==0; print('decoded:',out,'|',r['ms']/1000,'s on the air at 15 wpm |','low power' if 'power0' in o else o[:30])
r,_,_=run('0'*40,sec=3); assert r['result']==4 and r['onair']<=3010; print('time limit 3 s:',r['onair'],'ms')
for k in ('key','uart','ptt'):
    r,_,_=run('PARIS PARIS PARIS',**{k:1500}); assert r['result']==3 and r['onair']<=1510,(k,r); print('stopped by',k,'at 1500 ms: off after',r['onair'],'ms')
for t,kw,want in (('',{},1),('sos',{},1),('A!B',{},1),('A'*48,{},1),('A',{'f':14550000},1),('A',{'sec':0},1),('A',{'sec':61},1),('A',{'wpm':7},1),('A',{'wpm':26},1),('A',{'power':3},1),('A',{'allow':0},2),('A',{'scan':1},2),('A',{'dw':1},1),('A',{'dw':0},0)):
    r,_,o=run(t,**kw); assert r['result']==want and (r['onair']==0)==(want!=0),(t,kw,r)
print('refusals: 13 of 13, none went on the air')
random.seed(1)
for _ in range(400):
    t=''.join(random.choice(every+' ') for _ in range(random.randint(1,47))); run(t,sec=random.randint(1,60),wpm=random.randint(8,25),**random.choice(({},{'key':random.randint(0,60000)},{'uart':random.randint(0,60000)})))
print('400 random texts: always off within the limit')
