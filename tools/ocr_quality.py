"""Conservative, geometry-aware Traditional Chinese OCR. Never claims proofreading."""
import os, re, json, subprocess, tempfile, statistics, difflib, unicodedata
from pathlib import Path
from collections import defaultdict
from PIL import Image, ImageOps, ImageFilter

VERSION='2.9.2'
DICT=json.loads(Path(__file__).with_name('buddhist_dictionary.json').read_text('utf-8'))
CJK=r'[\u3400-\u9fff\uf900-\ufaff]'
def compact(s):return re.sub(r'\s+','',s)
def canonical(s):return unicodedata.normalize('NFC',compact(s))
def chinese_count(s):return len(re.findall(CJK,s))
def join_words(words):
    # Preserve Latin word spacing; do not insert spaces between Han glyphs.
    out=''
    for w in words:
        if out and re.search(r'[A-Za-z0-9]$',out) and re.match(r'[A-Za-z0-9]',w):out+=' '
        out+=w
    return out

def parse_tsv(tsv,orientation):
    groups=defaultdict(list)
    for row in tsv.splitlines()[1:]:
        a=row.split('\t',11)
        if len(a)!=12 or a[0]!='5':continue
        try:x,y,w,h=map(int,a[6:10]);c=float(a[10])
        except ValueError:continue
        s=a[11].strip()
        if c<0 or not s or w<=0 or h<=0:continue
        groups[tuple(a[1:5])].append((x,y,w,h,c,s))
    lines=[]
    for key,words in groups.items():
        words.sort(key=lambda z:(z[1],z[0]) if orientation=='vertical' else (z[0],z[1]))
        x=min(z[0] for z in words);y=min(z[1] for z in words)
        x2=max(z[0]+z[2] for z in words);y2=max(z[1]+z[3] for z in words)
        text=join_words([z[5] for z in words]);n=sum(len(z[5]) for z in words)
        lines.append({'x':x,'y':y,'w':x2-x,'h':y2-y,'key':key,'text':text,'n':n,'confidence':sum(z[4]*len(z[5]) for z in words)/n,'low':sum(len(z[5]) for z in words if z[4]<65)})
    return lines

def order_lines(lines,orientation):
    """For vertical text, separate clearly disjoint horizontal bands first.
    For horizontal text keep detected block order, then line order. Mark ambiguous layouts."""
    if not lines:return [],True
    if orientation=='horizontal':
        blocks=defaultdict(list)
        for l in lines:blocks[l['key'][:2]].append(l)
        # Tesseract PSM3 block order is its layout inference; global y sort
        # would interleave side-by-side columns.
        ordered=[l for b in blocks.values() for l in sorted(b,key=lambda z:(z['y'],z['x']))]
        return ordered,len(blocks)>1
    # Long columns identify the bands. Short headings/captions are assigned
    # by overlap or center distance. Non-disjoint bands are flagged, not guessed.
    tall=[l for l in lines if l['h']>=max(2*l['w'],1) and chinese_count(l['text'])>=5]
    if not tall:return sorted(lines,key=lambda z:(-z['x'],z['y'])),True
    median=statistics.median(l['h'] for l in tall)
    anchors=[l for l in tall if l['h']>=0.55*median]
    bands=[]
    for l in sorted(anchors,key=lambda z:z['y']):
        a,b=l['y'],l['y']+l['h']
        match=next((v for v in bands if min(b,v[1])-max(a,v[0])>=0.35*min(b-a,v[1]-v[0])),None)
        if match:match[0]=min(match[0],a);match[1]=max(match[1],b)
        else:bands.append([a,b,[]])
    bands.sort(key=lambda z:z[0]);ambiguous=False
    if any(a[1]>b[0] for a,b in zip(bands,bands[1:])):ambiguous=True
    for l in lines:
        a,b=l['y'],l['y']+l['h'];overlaps=[max(0,min(b,v[1])-max(a,v[0])) for v in bands]
        k=max(range(len(bands)),key=lambda j:(overlaps[j],-abs((a+b)/2-(bands[j][0]+bands[j][1])/2)))
        if sum(o>0.25*max(1,b-a) for o in overlaps)>1 or l['w']>1.5*l['h']:ambiguous=True
        bands[k][2].append(l)
    return [l for v in bands for l in sorted(v[2],key=lambda z:(-(z['x']+z['w']/2),z['y']))],ambiguous

def candidate(tsv,orientation,label):
    lines=parse_tsv(tsv,orientation);ordered,amb=order_lines(lines,orientation)
    text='\n'.join(l['text'] for l in ordered)
    n=sum(l['n'] for l in lines);han=chinese_count(text)
    conf=sum(l['confidence']*l['n'] for l in lines)/max(1,n)
    shape=sum(l['n'] for l in lines if (l['h']>1.8*l['w'] if orientation=='vertical' else l['w']>1.8*l['h']))/max(1,n)
    # Quality heuristic, not calibrated accuracy. Penalize fragmented/short OCR.
    score=conf*min(1,n/100)*(0.6+0.4*shape)*(0.7+0.3*min(1,han/max(1,n)*1.5))
    return dict(text=text,orientation=orientation,label=label,confidence=round(conf,1),score=score,chars=n,han=han,low=sum(l['low'] for l in lines),ambiguous=amb)

def recognize_one(path,orientation,label):
    lang,psm=('chi_tra_vert','5') if orientation=='vertical' else ('chi_tra+eng','3')
    env={**os.environ,'OMP_THREAD_LIMIT':'1'}
    cmd=['tesseract',str(path),'stdout','-l',lang,'--oem','1','--psm',psm,'tsv']
    try:
        r=subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=160,check=True,env=env)
        return candidate(r.stdout,orientation,label)
    except (OSError,subprocess.SubprocessError) as e:
        print('OCR pass failed:',label,str(e)[:180],flush=True);return None

def split_vertical_bands(im):
    """Detect wide horizontal whitespace valleys before vertical OCR.
    Avoid cutting top/bottom margins or short isolated captions. Conservative.
    """
    w,h=im.size;gray=im.convert('L').crop((int(w*.06),0,int(w*.94),h))
    ink=gray.point([255 if v<140 else 0 for v in range(256)])
    density=list(ink.resize((1,h),Image.Resampling.BOX).getdata())
    gaps=[];start=None
    for y,v in enumerate(density+[255]):
        if v<=1 and start is None:start=y
        elif v>1 and start is not None:
            if y-start>=max(18,h*.018):
                mid=(start+y)//2
                if .20*h<mid<.80*h:gaps.append(mid)
            start=None
    # At least 12% of page height between cuts, keep stronger/longer gaps if clustered.
    cuts=[0]
    for k in gaps:
        if k-cuts[-1]>=.12*h and h-k>=.12*h:cuts.append(k)
    cuts.append(h)
    return [(cuts[k],cuts[k+1]) for k in range(len(cuts)-1)]

def recognize(path,orientation,label):
    if orientation!='vertical':return recognize_one(path,orientation,label)
    with Image.open(path) as im:
        bands=split_vertical_bands(im)
        if len(bands)==1:return recognize_one(path,orientation,label)
        parts=[]
        for k,(y0,y1) in enumerate(bands):
            crop=Path(path).with_name(f'band-{k}.png')
            im.crop((0,y0,im.width,y1)).save(crop)
            try:
                c=recognize_one(crop,orientation,label)
                if c and c['chars']:parts.append(c)
            finally:crop.unlink(missing_ok=True)
        if not parts:return None
    n=sum(c['chars'] for c in parts)
    return {'text':'\n\n'.join(c['text'] for c in parts),'orientation':orientation,'label':label+'-banded','chars':n,'han':sum(c['han'] for c in parts),'confidence':round(sum(c['confidence']*c['chars'] for c in parts)/n,1),'score':sum(c['score']*c['chars'] for c in parts)/n,'low':sum(c['low'] for c in parts),'ambiguous':len(parts)!=len(bands) or any(c['ambiguous'] for c in parts)}

def choose(a,b):
    valid=[c for c in (a,b) if c and c['chars']>=8]
    if not valid:return None
    maxn=max(c['han'] for c in valid)
    return max(valid,key=lambda c:c['score']*(0.6+0.4*min(1,c['han']/max(1,maxn))))

def correction(text,other):
    """Only exact dictionary candidates corroborated by same local context in second pass.
    Never globally normalize variant glyphs or guess mantra/sutra wording."""
    changes=[];suspect=[];alt=canonical(other)
    if not text:return text,changes,suspect
    # Same paragraph may contain protected material: conservative no replacement.
    protected=bool(re.search(r'咒曰|咒語|真言曰|陀羅尼曰|梵文|音譯|異體字|經文如下',text))
    # Collect edits against original string, apply right-to-left; no cross-line edits.
    edits=[]
    for bad,good in DICT['candidates'].items():
        for m in re.finditer(re.escape(bad),text):
            left=canonical(text[max(0,m.start()-8):m.start()])[-3:];right=canonical(text[m.end():m.end()+8])[:3]
            support=bool(len(left)>=2 and len(right)>=2 and alt.count(left+good+right)==1)
            if support and not protected:edits.append((m.start(),m.end(),bad,good))
            else:suspect.append({'candidate':bad,'suggestion':good})
    for start,end,bad,good in sorted(edits,reverse=True):
        if text[start:end]!=bad:continue
        text=text[:start]+good+text[end:];changes.append({'from':bad,'to':good,'evidence':'second-pass-context'})
    return text,changes,suspect

def analyze(image,work):
    """3 recognition passes: two directions, then enhanced image in best direction."""
    work=Path(work);work.mkdir(parents=True,exist_ok=True)
    im=image.convert('RGB');s=2600/max(im.size)
    if s>1:im=im.resize((round(im.width*s),round(im.height*s)),Image.Resampling.LANCZOS)
    original=work/'ocr-source.png';im.save(original)
    a=recognize(original,'vertical','vertical-original');b=recognize(original,'horizontal','horizontal-original');primary=choose(a,b)
    if not primary:return '',{'version':VERSION,'state':'no-text','notes':['未取得可用文字'],'attempts':2,'corrections':[],'model':os.environ.get('TENDBC_OCR_MODEL','system')}
    enhanced=work/'ocr-enhanced.png';ImageOps.autocontrast(ImageOps.grayscale(im),cutoff=1).filter(ImageFilter.UnsharpMask(radius=1.1,percent=100,threshold=3)).save(enhanced)
    second=recognize(enhanced,primary['orientation'],'enhanced-second-pass')
    selected=choose(primary,second);other=primary if selected is second else second
    raw=selected['text'];othertext=other['text'] if other else ''
    agreement=round(difflib.SequenceMatcher(None,canonical(raw),canonical(othertext),autojunk=False).ratio(),3) if other else None
    text,edits,suspect=correction(raw,othertext)
    notes=[]
    if selected['confidence']<82 or selected['low']/max(1,selected['chars'])>0.12:notes.append('部分文字辨識信心偏低')
    if agreement is None or agreement<.90:notes.append('兩次辨識結果存在差異')
    if selected['ambiguous'] or (a and b and min(a['score'],b['score'])>0.85*max(a['score'],b['score'])):notes.append('多欄或混合版面順序待核對')
    if suspect:notes.append('部分佛學詞彙待核對')
    if selected['han']<15:notes.append('本頁文字量少，可能為封面、照片或辨識不足')
    if re.search(r'咒曰|咒語|真言曰|陀羅尼曰|梵文|音譯',raw):notes.append('咒語或音譯請對照原版')
    return text,dict(version=VERSION,state='needs-review' if notes else 'auto-checked',orientation=selected['orientation'],confidence=selected['confidence'],agreement=agreement,notes=notes,corrections=edits,suspects=suspect,rawText=raw if edits else None,attempts=3,source=selected['label'],model=os.environ.get('TENDBC_OCR_MODEL','system'))
