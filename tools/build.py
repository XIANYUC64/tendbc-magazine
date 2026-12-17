"""V2.9.1: public catalog discovery and server-side PDF rendering. No LINE credentials."""
import argparse, hashlib, json, re, shutil, subprocess, tempfile, os, time
from pathlib import Path
from urllib.parse import urljoin, urlsplit, quote
from datetime import datetime, timezone
import requests, fitz
from bs4 import BeautifulSoup
from PIL import Image
ROOT=Path(__file__).resolve().parents[1]; SITE=ROOT/'site'; HOME='https://tdbc.org.tw/'
MAX_PDF=150*1024**2; MAX_SITE=850*1024**2
SESSION=requests.Session(); SESSION.headers['User-Agent']='TENDBC-MobileReader/2.9.1 (public magazine sync)'
def safe_url(s,base=HOME,pdf=False):
    if not s:return ''
    u=urljoin(base,str(s)); p=urlsplit(u)
    if p.scheme!='https' or p.netloc.lower() not in ('tdbc.org.tw','www.tdbc.org.tw'):return ''
    if pdf and (not p.path.startswith('/wp-content/uploads/') or not p.path.lower().endswith('.pdf')):return ''
    return quote(u,safe=':/?&=%#;+@,~-._')
def get(url,stream=False):
    for _ in range(4):
        if not safe_url(url):raise ValueError('非官網網址')
        r=SESSION.get(url,timeout=(15,90),stream=stream,allow_redirects=False)
        if r.is_redirect:
            url=urljoin(url,r.headers.get('Location',''));r.close();continue
        r.raise_for_status();return r
    raise ValueError('redirect limit')
def fetch_html(url):
    with get(url) as r:return r.content.decode('utf-8',errors='replace')
def year_links(html):
    out={}
    for a in BeautifulSoup(html,'html.parser').find_all('a',href=True):
        t=re.sub(r'\s+','',a.get_text());m=re.fullmatch(r'(20\d{2})年1[~～－–-]12期',t);u=safe_url(a['href'])
        if m and u:out[int(m[1])]=u
    return out
def issue_rows(html,year,url):
    options={}
    for m in re.finditer(r'window\.option_(df_\d+)\s*=\s*(\{[^\r\n]*?\})\s*;',html):
        try:options[m[1]]=json.loads(m[2])
        except ValueError:pass
    result={};cn='一 二 三 四 五 六 七 八 九 十 十一 十二'.split()
    for el in BeautifulSoup(html,'html.parser').select('._df_thumb[id]'):
        ident=el['id'];t=re.sub(r'\s+','',el.get_text());m=re.fullmatch(r'(0?[1-9]|1[0-2]|[一二三四五六七八九十]{1,2})月(?:份|號)?',t)
        if not m:continue
        mo=int(m[1]) if m[1].isdigit() else cn.index(m[1])+1 if m[1] in cn else 0
        pdf=safe_url(options.get(ident,{}).get('source'),url,pdf=True)
        if not pdf or not 1<=mo<=12:continue
        result[mo]={'year':year,'month':mo,'yearUrl':url,'original':pdf,'pdf':pdf,'cover':safe_url(el.get('thumb'),url),'exact':True,'bookId':ident,'sourceType':'DearFlip'}
    return list(result.values())
def readjson(path,default):return json.loads(path.read_text('utf-8')) if path.exists() else default
def writejson(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),'utf-8');tmp.replace(path)
def ident(i):return f"{i['year']:04d}-{i['month']:02d}"
def sorted_rows(rows):return sorted(rows,key=lambda i:(i['year'],i['month']),reverse=True)
def sync_catalog(rows, report=None):
    years={i['year']:i['yearUrl'] for i in rows};years.update(year_links(fetch_html(HOME)));merged={ident(i):i for i in rows};good=0
    for y,u in sorted(years.items(),reverse=True):
        try:
            new=issue_rows(fetch_html(u),y,u)
            if not new:raise ValueError('找不到 DearFlip')
            for i in new:merged[ident(i)]=i
            good+=1
            if report is not None:report['years_ok'].append(y)
        except Exception as e:
            print(f'{y}: {e}; 保留舊資料',flush=True)
            if report is not None:report['years_failed'].append(y)
    if not good:raise RuntimeError('未取得任何年度；保留舊資料')
    return sorted_rows(merged.values())
def download(url,path):
    if not safe_url(url,pdf=True):raise ValueError('非法 PDF 網址')
    with get(url,True) as r,path.open('wb') as f:
        n=0
        for chunk in r.iter_content(512*1024):
            n+=len(chunk)
            if n>MAX_PDF:raise ValueError('PDF 超過 150 MiB')
            f.write(chunk)
    with path.open('rb') as f:
        if f.read(5)!=b'%PDF-':raise ValueError('不是 PDF')
def render(page,side):
    s=side/max(page.rect.width,page.rect.height);p=page.get_pixmap(matrix=fitz.Matrix(s,s),alpha=False,colorspace=fitz.csRGB)
    return Image.frombytes('RGB',(p.width,p.height),p.samples)
def ocr_page(page,work):
    # Compare vertical and horizontal recognition; never mark as proofread.
    fn=work/'ocr.png';render(page,2200).save(fn);candidates=[]
    for lang,psm in [('chi_tra_vert','5'),('chi_tra+eng','3')]:
        try:
            r=subprocess.run(['tesseract',str(fn),'stdout','-l',lang,'--psm',psm,'tsv'],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=100,check=True,env={**os.environ,'OMP_THREAD_LIMIT':'1'})
            lines={};weight=0;count=0
            for row in r.stdout.splitlines()[1:]:
                a=row.split('\t',11)
                if len(a)<12:continue
                w=a[11].strip()
                try:c=float(a[10])
                except ValueError:continue
                if not w or c<0:continue
                lines.setdefault(tuple(a[1:5]),[]).append(w);weight+=c*len(w);count+=len(w)
            text='\n'.join(''.join(ws) if lang.endswith('_vert') else ' '.join(ws) for ws in lines.values())
            if count>=15:candidates.append((weight/count*min(1,count/100),text))
        except (subprocess.SubprocessError,OSError) as e:print('OCR:',str(e)[:150],flush=True)
    return max(candidates,key=lambda c:c[0])[1] if candidates else ''
def convert(i,pdf,ocr=False,ocr_pages=None,local=False):
    key=ident(i);target=SITE/'issues'/key;target.parent.mkdir(parents=True,exist_ok=True)
    with pdf.open('rb') as f:sha=hashlib.file_digest(f,'sha256').hexdigest()
    rows=[]
    with tempfile.TemporaryDirectory(dir=target.parent,prefix='.stage-') as d,fitz.open(pdf) as doc:
        stage=Path(d);n=len(doc)
        if not 1<=n<=300 or doc.needs_pass:raise ValueError('PDF 頁數超限或有密碼')
        for p in doc:
            num=p.number+1;im=render(p,1600);name=f'{num:03d}.webp';im.save(stage/name,format='WEBP',quality=82,method=4)
            text=p.get_text('text',sort=True).strip();kind='none'
            if len(re.sub(r'\s','',text))>=60:kind='pdf-unreviewed'
            elif ocr and (ocr_pages is None or num in ocr_pages):text=ocr_page(p,stage);kind='ocr-unreviewed' if text else 'none'
            else:text=''
            rows.append({'page':num,'image':name,'width':im.width,'height':im.height,'text':text,'kind':kind});print(f'{key}: {num}/{n} {kind}',flush=True)
        (stage/'ocr.png').unlink(missing_ok=True)
        manifest={'id':key,'year':i['year'],'month':i['month'],'source':i['pdf'],'sha256':sha,'pages':rows,'ocrRequested':bool(ocr and ocr_pages is None),'localSample':local,'converted':datetime.now(timezone.utc).isoformat()}
        writejson(stage/'issue.json',manifest)
        total=sum(f.stat().st_size for f in SITE.rglob('*') if f.is_file() and not (target in f.parents))
        if total>MAX_SITE:raise ValueError('轉換後網站超過 850 MiB 預警上限，未發布本期')
        old=target.with_name('.old-'+key)
        if old.exists():shutil.rmtree(old)
        if target.exists():target.rename(old)
        try:stage.rename(target)
        except Exception:
            if old.exists():old.rename(target)
            raise
        if old.exists():shutil.rmtree(old)
    return manifest
def publish_catalog(rows):
    result=[]
    for i in sorted_rows(rows):
        j=dict(i);m=readjson(SITE/'issues'/ident(i)/'issue.json',{});ready=bool(m.get('pages')) and m.get('source')==i['pdf']
        j.update({'id':ident(i),'ready':ready,'pages':len(m.get('pages',[])) if ready else 0,'ocrPages':sum(x['kind']!='none' for x in m.get('pages',[])) if ready else 0})
        if ready:j['manifest']=f'issues/{ident(i)}/issue.json';j['preview']=f'issues/{ident(i)}/001.webp'
        else:j.pop('manifest',None);j.pop('preview',None)
        result.append(j)
    writejson(SITE/'catalog.json',result);return result
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--offline',action='store_true');ap.add_argument('--local-pdf',type=Path);ap.add_argument('--issue');ap.add_argument('--limit',type=int,default=2);ap.add_argument('--ocr',action='store_true');ap.add_argument('--ocr-pages',default='');ap.add_argument('--refresh',action='store_true');a=ap.parse_args()
    rows=readjson(SITE/'catalog.json',[]);before={ident(i) for i in rows};failures=0
    before_ready={ident(i) for i in rows if i.get('ready')}
    online=not a.offline and not a.local_pdf
    report={'schema':1,'version':'2.9.1','started_at':datetime.now(timezone.utc).isoformat(),
            'trigger':os.environ.get('GITHUB_EVENT_NAME','local'),'run_id':os.environ.get('GITHUB_RUN_ID',''),
            'years_ok':[],'years_failed':[],'catalog_ok':False,'attempted':[], 'converted':[], 'failed':[],
            'capacity_blocked':False,'requested_issue':a.issue or None,'ocr_requested':a.ocr}
    if not a.offline:
        try:
            rows=sync_catalog(rows,report)
            report['catalog_ok']=True
        except Exception as e:
            print('同步失敗，保留已知目錄：',e,flush=True);failures+=1
        failures+=len(report['years_failed'])
    if a.local_pdf:
        i=next((i for i in rows if ident(i)==a.issue),None)
        if not i:ap.error('--issue 必須是已知刊期（YYYY-MM），請核對 PDF 封面')
        convert(i,a.local_pdf,a.ocr,set(map(int,a.ocr_pages.split(','))) if a.ocr_pages else None,True)
    elif not a.offline:
        count=0
        if a.issue and not any(ident(i)==a.issue for i in rows):
            print('指定刊期未找到：',a.issue,flush=True);failures+=1;report['failed'].append(a.issue)
        for i in sorted(sorted_rows(rows),key=lambda x: bool(readjson(SITE/'issues'/ident(x)/'issue.json',{}).get('pages'))):
            if a.issue and ident(i)!=a.issue:continue
            old=readjson(SITE/'issues'/ident(i)/'issue.json',{});same=old.get('source')==i['pdf'] and bool(old.get('pages'))
            if same and not a.refresh and (not a.ocr or old.get('ocrRequested')):continue
            if count>=max(0,a.limit):break
            if sum(f.stat().st_size for f in SITE.rglob('*') if f.is_file())>MAX_SITE:
                print('網站接近容量上限，停止新增');report['capacity_blocked']=True;failures+=1;break
            count+=1;key=ident(i);report['attempted'].append(key)
            try:
                with tempfile.TemporaryDirectory() as d:
                    p=Path(d)/'issue.pdf';download(i['pdf'],p);convert(i,p,a.ocr)
                report['converted'].append(key)
            except Exception as e:
                print(key,'失敗，保留原有版本：',e,flush=True);failures+=1;report['failed'].append(key)
            time.sleep(1)
    result=publish_catalog(rows);ready={ident(i) for i in result if i['ready']};now=datetime.now(timezone.utc).isoformat()
    print(f'已發現 {len(result)} 期，已轉換 {len(ready)} 期；錯誤 {failures}',flush=True)
    writejson(SITE/'status.json',{'updated':now,'errors':failures,'ready':len(ready),'total':len(result)})
    # Only a genuine online sync updates last_sync. Publish-only and local imports
    # must not masquerade as a successful website sync.
    if online:
        previous=readjson(SITE/'last_sync.json',{})
        state='ok' if failures==0 and report['catalog_ok'] else ('partial' if report['catalog_ok'] else 'failed')
        report.update({'finished_at':now,'result':state,'errors':failures,'total':len(result),'ready':len(ready),
                       'new_issues':sorted({ident(i) for i in result}-before,reverse=True),
                       'newly_ready':sorted(ready-before_ready,reverse=True),
                       'last_success_at':now if state=='ok' else previous.get('last_success_at')})
        writejson(SITE/'last_sync.json',report)
        print('同步紀錄：',state,'；新增',len(report['new_issues']),'期；本次完成',len(report['converted']),'期',flush=True)
if __name__=='__main__':main()
