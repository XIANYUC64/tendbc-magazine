"""V2.9.2: public catalog discovery and server-side PDF rendering. No LINE credentials."""
import argparse, hashlib, json, re, shutil, subprocess, tempfile, os, time
from pathlib import Path
from urllib.parse import urljoin, urlsplit, quote
from datetime import datetime, timezone
import requests, fitz
from ocr_quality import analyze, VERSION as OCR_VERSION, compact
from bs4 import BeautifulSoup
from PIL import Image
ROOT=Path(__file__).resolve().parents[1]; SITE=ROOT/'site'; HOME='https://tdbc.org.tw/'
MAX_PDF=150*1024**2; MAX_SITE=850*1024**2
SESSION=requests.Session(); SESSION.headers['User-Agent']='TENDBC-MobileReader/2.9.2 (public magazine sync)'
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
    return analyze(render(page,2600),work)
def quality_row(row,text,meta):
    # A failed or substantially shorter pass must not erase existing text.
    old=row.get('text','') or '';new=text or ''
    if row.get('kind')=='human-reviewed':return row
    if old and (not new or len(compact(new))<0.70*len(compact(old))):
        row['ocrQuality']={**meta,'state':'retained','notes':list(meta.get('notes',[]))+['新版辨識不足，保留原有文字']}
    else:
        if old and old!=new:row.setdefault('previousText',old)
        row.update(text=new,kind=('ocr-auto-corrected' if meta.get('corrections') else 'ocr-auto-checked') if new else 'none',ocrQuality=meta)
    return row

def upgrade_existing(i):
    key=ident(i);target=SITE/'issues'/key;manifest=readjson(target/'issue.json',{})
    if not manifest.get('pages') or manifest.get('source')!=i['pdf']:raise ValueError('本地刊期或來源不符')
    with tempfile.TemporaryDirectory() as d:
        for row in manifest['pages']:
            if row.get('kind')=='human-reviewed':continue
            name=row['image']
            if not re.fullmatch(r'\d{3}\.webp',name):raise ValueError('非預期圖片檔名')
            with Image.open(target/name) as im:text,meta=analyze(im,Path(d))
            quality_row(row,text,meta)
            print(f"{key}: {row['page']}/{len(manifest['pages'])} {row.get('ocrQuality',{}).get('state')}；修正 {len(meta.get('corrections',[]))}",flush=True)
    manifest.update(ocrVersion=OCR_VERSION,ocrRequested=True,ocrUpdated=datetime.now(timezone.utc).isoformat(),ocrInput='existing-webp')
    writejson(target/'issue.json',manifest)
    return manifest

def convert(i,pdf,ocr=False,ocr_pages=None,local=False):
    key=ident(i);target=SITE/'issues'/key;target.parent.mkdir(parents=True,exist_ok=True)
    with pdf.open('rb') as f:sha=hashlib.file_digest(f,'sha256').hexdigest()
    rows=[]
    with tempfile.TemporaryDirectory(dir=target.parent,prefix='.stage-') as d,fitz.open(pdf) as doc:
        stage=Path(d);n=len(doc)
        if not 1<=n<=300 or doc.needs_pass:raise ValueError('PDF 頁數超限或有密碼')
        for p in doc:
            num=p.number+1;im=render(p,1600);name=f'{num:03d}.webp';im.save(stage/name,format='WEBP',quality=82,method=4)
            text=p.get_text('text',sort=True).strip();kind='pdf-unreviewed' if len(compact(text))>=60 else 'none'
            row={'page':num,'image':name,'width':im.width,'height':im.height,'text':text if kind!='none' else '', 'kind':kind}
            if ocr and (ocr_pages is None or num in ocr_pages):
                new,meta=ocr_page(p,stage);quality_row(row,new,meta)
            rows.append(row);print(f"{key}: {num}/{n} {row['kind']} {row.get('ocrQuality',{}).get('state','')}",flush=True)
        for fn in ('ocr-source.png','ocr-enhanced.png'):(stage/fn).unlink(missing_ok=True)
        manifest={'id':key,'year':i['year'],'month':i['month'],'source':i['pdf'],'sha256':sha,'pages':rows,'ocrRequested':bool(ocr and ocr_pages is None),'localSample':local,'converted':datetime.now(timezone.utc).isoformat()}
        if ocr and ocr_pages is None:manifest.update(ocrVersion=OCR_VERSION,ocrInput='original-pdf')
        previous=readjson(target/'issue.json',{})
        if previous.get('sha256')==sha:
            bypage={r['page']:r for r in previous.get('pages',[])}
            for row in rows:
                old=bypage.get(row['page'],{})
                if old.get('kind')=='human-reviewed' or (old.get('text') and len(compact(row.get('text','')))<.70*len(compact(old['text']))):
                    for k in ('text','kind','previousText'):
                        if k in old:row[k]=old[k]
                    row['ocrQuality']={'version':OCR_VERSION,'state':'retained','notes':['保留同一原始 PDF 的既有文字'],'corrections':[]}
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
        if ready:
            j['ocrVersion']=m.get('ocrVersion','')
            j['ocrAttemptedPages']=sum(bool(p.get('ocrQuality')) for p in m['pages'])
            j['ocrRetainedPages']=sum(p.get('ocrQuality',{}).get('state')=='retained' for p in m['pages'])
            j['ocrNeedsReview']=sum(p.get('ocrQuality',{}).get('state') in ('needs-review','retained','no-text') for p in m['pages'])
        if ready:j['manifest']=f'issues/{ident(i)}/issue.json';j['preview']=f'issues/{ident(i)}/001.webp'
        else:j.pop('manifest',None);j.pop('preview',None)
        result.append(j)
    writejson(SITE/'catalog.json',result);return result
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--offline',action='store_true');ap.add_argument('--local-pdf',type=Path);ap.add_argument('--issue');ap.add_argument('--limit',type=int,default=2);ap.add_argument('--ocr',action='store_true');ap.add_argument('--ocr-pages',default='');ap.add_argument('--refresh',action='store_true');ap.add_argument('--ocr-existing',action='store_true',help='僅校正既有圖片，不連官網');a=ap.parse_args()
    if a.ocr_existing and (a.local_pdf or a.offline):ap.error('--ocr-existing 不可與 offline/local-pdf 並用')
    if a.ocr_existing:a.ocr=True
    rows=readjson(SITE/'catalog.json',[]);before={ident(i) for i in rows};failures=0
    before_ready={ident(i) for i in rows if i.get('ready')}
    online=not a.offline and not a.local_pdf and not a.ocr_existing
    report={'schema':1,'version':'2.9.2','started_at':datetime.now(timezone.utc).isoformat(),
            'trigger':os.environ.get('GITHUB_EVENT_NAME','local'),'run_id':os.environ.get('GITHUB_RUN_ID',''),
            'years_ok':[],'years_failed':[],'catalog_ok':False,'attempted':[], 'converted':[], 'failed':[],
            'capacity_blocked':False,'requested_issue':a.issue or None,'ocr_requested':a.ocr,'ocr_existing':a.ocr_existing,'ocr_upgraded':[],'failure_details':{}}
    if not a.offline and not a.ocr_existing:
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
            if a.ocr_existing and not same:
                if a.issue:
                    failures+=1;report['failed'].append(ident(i));report['failure_details'][ident(i)]='指定刊期尚無可用的原版圖片或來源不同'
                continue
            if same and not a.refresh and (not a.ocr or old.get('ocrVersion')==OCR_VERSION):continue
            if same and a.ocr and (a.ocr_existing or not a.refresh):use_existing=True
            else:use_existing=False
            if count>=max(0,a.limit):break
            if not use_existing and sum(f.stat().st_size for f in SITE.rglob('*') if f.is_file())>MAX_SITE:
                print('網站接近容量上限，停止新增');report['capacity_blocked']=True;failures+=1;break
            count+=1;key=ident(i);report['attempted'].append(key)
            try:
                if use_existing:
                    upgrade_existing(i);report['ocr_upgraded'].append(key)
                else:
                    with tempfile.TemporaryDirectory() as d:
                        p=Path(d)/'issue.pdf';download(i['pdf'],p);convert(i,p,a.ocr)
                report['converted'].append(key)
            except Exception as e:
                print(key,'失敗，保留原有版本：',e,flush=True);failures+=1;report['failed'].append(key);report['failure_details'][key]=str(e)[:500]
            time.sleep(1)
    result=publish_catalog(rows);ready={ident(i) for i in result if i['ready']};now=datetime.now(timezone.utc).isoformat()
    print(f'已發現 {len(result)} 期，已轉換 {len(ready)} 期；錯誤 {failures}',flush=True)
    writejson(SITE/'status.json',{'updated':now,'errors':failures,'ready':len(ready),'total':len(result)})
    # Only a genuine online sync updates last_sync. Publish-only and local imports
    # must not masquerade as a successful website sync.
    if a.ocr_existing:
        report.update(finished_at=now,result='ok' if not failures else 'partial',errors=failures,total=len(result),ready=len(ready))
        writejson(SITE/'last_ocr.json',report)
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
