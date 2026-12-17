"""Write an Actions summary; do not claim publication until deploy succeeds."""
import json, os
from pathlib import Path
site=Path(__file__).resolve().parents[1]/'site'
s=json.loads((site/'status.json').read_text('utf-8'))
lines=['## 十方月刊 V2.9.2',f"- 已轉換：{s['ready']} / {s['total']} 期",f"- 本次處理錯誤數：{s['errors']}"]
if os.environ.get('LIMIT')=='0':
    lines.append('- 本次僅發布現有資料，未執行官網同步。')
elif os.environ.get('OCR_EXISTING')=='true':
    r=json.loads((site/'last_ocr.json').read_text('utf-8'))
    if r.get('run_id')!=os.environ.get('GITHUB_RUN_ID',''):raise RuntimeError('OCR 紀錄不是本次執行結果')
    lines += [f"- 本次圖片重新辨識：{len(r['ocr_upgraded'])} 期", f"- 失敗：{len(r['failed'])} 期", '- 詳細紀錄：site/last_ocr.json（未連線官網，不覆蓋上次同步時間）']
    if r['errors']: print('::warning::部分 OCR 校正未成功。')
else:
    p=site/'last_sync.json'
    if not p.exists():raise RuntimeError('缺少本次同步紀錄')
    r=json.loads(p.read_text('utf-8'))
    if r.get('run_id')!=os.environ.get('GITHUB_RUN_ID',''):raise RuntimeError('同步紀錄不是本次執行結果')
    lines += [f"- 同步結果：{r['result']}",f"- 本次完成：{len(r['converted'])} 期",f"- 發現新刊：{len(r['new_issues'])} 期",f"- 失敗年度：{len(r['years_failed'])}",f"- 上次完整成功：{r['last_success_at'] or '尚無紀錄'}",'- 詳細紀錄：site/last_sync.json']
    if r['result']!='ok': print('::warning::本次月刊同步未完整成功，請查看同步紀錄及日誌。')
lines.append('- 本摘要為建置及提交結果；Pages 是否發布成功請查看 deploy job。')
text='\n'.join(lines)+'\n'; print(text)
if os.environ.get('GITHUB_STEP_SUMMARY'):
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as f:f.write(text)
