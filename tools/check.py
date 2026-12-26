#!/usr/bin/env python3
"""檢查整個 repo：狀態、個資、連結、閱讀時間、算式、圖、涵蓋率、題數、檔案位置。

用法：
    python3 tools/check.py                      # 全部檢查，幾秒鐘，不用連網
    python3 tools/check.py --github             # 再用 GitHub 的轉換器查算式（要先用 gh 登入）
    python3 tools/check.py --record "做了什麼"    # 全部過了，就在 docs/進步軌跡.md 加一列

只用 Python 內建功能。編號對應 docs/審核標準.md。
第 1、2、5、7、9 條要換人或換模型判斷，這裡查不到，做法見 tools/審核說明.md。
"""
import collections
import csv
import datetime
import html
import json
import os
import re
import struct
import subprocess
import sys
import unicodedata
import xml.dom.minidom
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.stdout.reconfigure(encoding='utf-8')
SITE = 'https://ericmlyang.github.io/taiwan-hydraulic-engineer-exam/'
REPO = 'https://github.com/EricMLYang/taiwan-hydraulic-engineer-exam/blob/main/'
LOG = 'docs/進步軌跡.md'
SUBJECTS = ['流體力學', '渠道水力學', '水文學', '大地工程學', '水資源工程與規劃', '水利工程']


def git(*args):
    return subprocess.run(['git', '-c', 'core.quotepath=false', *args], capture_output=True, encoding='utf-8').stdout


# 已追蹤的檔，加上還沒 commit 的新檔；.gitignore 擋掉的（例如 people/）不看
FILES = sorted({f for f in git('ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0') if f and os.path.exists(f)})
FILESET = set(FILES)
TEXT = {f: open(f, encoding='utf-8-sig').read() for f in FILES if f.endswith(('.md', '.html', '.js', '.mjs', '.py', '.csv', '.svg'))}
MD = [f for f in TEXT if f.endswith('.md')]
SOLUTIONS = [f for f in MD if re.fullmatch(r'solutions/(?!思考題)[^/]+/1\d\d-[一二三四五六七八]\.md', f)]
THINKING = [f for f in MD if re.fullmatch(r'solutions/思考題/\d\d-.+\.md', f)]
MATERIALS = [f for f in MD if re.fullmatch(r'subjects/0\d-[^/]+/教材/\d-.+\.md', f)]
PAGES = [f for f in TEXT if f.startswith('subjects/') and f.endswith('.html')]
FIGURES = [f for f in TEXT if f.endswith('.svg')]
RESULTS = []


def report(number, name, errors, info):
    RESULTS.append((number, name, list(errors), info))


def head(f):
    return '\n'.join(TEXT[f].split('\n')[:6])


# ── 第 3 條　老實標示 ─────────────────────────────────────────
STATUS = {}
for f in SOLUTIONS + THINKING:
    m = re.search(r'狀態：(草稿|雙模型一致|人工核對)', head(f))
    if m:
        STATUS[f] = m[1]


def check_status():
    errors = [f'{f}：開頭沒有寫狀態' for f in SOLUTIONS + THINKING if f not in STATUS]
    errors += [f'{f}：開頭沒有寫狀態' for f in MATERIALS if '狀態：' not in head(f)]
    report(3, '老實標示', errors, f'教材 {len(MATERIALS)}、詳解 {len(SOLUTIONS)}、思考題 {len(THINKING)}')


# ── 第 4 條　沒有個資 ─────────────────────────────────────────
def private_exif(path):
    """JPEG 裡有沒有 GPS、相機、作者這類欄位。"""
    data, i = open(path, 'rb').read(), 2
    while i < len(data) - 4 and data[i] == 0xFF and data[i + 1] != 0xDA:
        size = struct.unpack('>H', data[i + 2:i + 4])[0]
        block = data[i + 4:i + 2 + size]
        if block[:4] == b'Exif':
            tiff = block[6:]
            end = '<' if tiff[:2] == b'II' else '>'
            start = struct.unpack(end + 'I', tiff[4:8])[0]
            count = struct.unpack(end + 'H', tiff[start:start + 2])[0]
            tags = {struct.unpack(end + 'H', tiff[start + 2 + 12 * k:start + 4 + 12 * k])[0] for k in range(count)}
            return bool(tags & {0x010F, 0x0110, 0x013B, 0x013C, 0x8298, 0x8825})
        i += 2 + size
    return False


def check_privacy():
    anonymous = re.compile(r'@users\.noreply\.github\.com$|^noreply@(github|anthropic)\.com$')
    errors = [f'{f}：people/ 是個人資料，不能放進來' for f in git('ls-files', '-z', 'people').split('\0') if f]
    mails = set(git('log', '--format=%ae%n%ce').split()) | set(git('config', 'user.email').split())
    errors += [f'作者信箱不是匿名的（共 {n} 個）' for n in [sum(not anonymous.search(x) for x in mails)] if n]
    for f, t in TEXT.items():
        for x in re.findall(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', t):
            if not anonymous.search(x) and not f.endswith('.py'):
                errors.append(f'{f}：出現信箱')
    errors += [f'{f}：圖片帶了拍攝地點、相機或作者' for f in FILES if f.lower().endswith(('.jpg', '.jpeg')) and private_exif(f)]
    report(4, '沒有個資', errors, '作者欄、文字、圖片中繼資料、people/')


# ── 第 6 條　走得通 ───────────────────────────────────────────
def anchors(t):
    """GitHub 會替每個標題產生的錨點。"""
    out, seen = set(), collections.Counter()
    for h in re.findall(r'^#{1,6} (.+?)\s*$', re.sub(r'^```.*?^```', '', t, flags=re.M | re.S), re.M):
        h = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', h)
        s = re.sub(r'[^\w\- ]', '', re.sub(r'[*`]', '', h).strip().lower()).replace(' ', '-')
        out.add(f'{s}-{seen[s]}' if seen[s] else s)
        seen[s] += 1
    return out


def check_links():
    graph, errors, total, cache = collections.defaultdict(set), [], 0, {}
    for f in FILES:
        if not f.endswith(('.md', '.html')):
            continue
        # 網頁只看屬性：程式碼裡的 a[i](t) 不是連結
        text = TEXT[f] if f.endswith('.md') else TEXT[f].replace('](', '] (')
        for a, b, c in re.findall(r'\]\(<?([^)\s>]+)|(?:href|src)="([^"$]+)"|data-gh="([^"$]+)"', text):
            path, _, anchor = unquote(a or b or c).partition('#')
            if path.startswith(SITE):
                target = path[len(SITE):].split('?')[0] or 'index.html'
            elif path.startswith(REPO):
                target = path[len(REPO):]
            elif re.match(r'[a-z]+:', path) or '<' in path:
                continue
            elif c:
                target = path
            else:
                target = os.path.normpath(os.path.join(os.path.dirname(f), path)) if path else f
            total += 1
            if target not in FILESET:
                if target + '/README.md' in FILESET:
                    target += '/README.md'
                elif not os.path.isdir(target):
                    errors.append(f'{f}：連到不存在的 {target}')
                    continue
            graph[f].add(target)
            if anchor and target.endswith('.md'):
                cache.setdefault(target, anchors(TEXT[target]))
                if anchor not in cache[target]:
                    errors.append(f'{f}：{target} 沒有 #{anchor} 這一節')
    # 首頁和短片清單的連結是程式產生的，另外補進來
    films = ['subjects/' + p + '.html' for p in re.findall(r"\['(0\d-[^']+)'", TEXT['subjects/anim.js'])]
    errors += [f'subjects/anim.js：連到不存在的 {p}' for p in films if p not in FILESET]
    graph['subjects/短片.html'] |= set(films)
    for name, folder in re.findall(r"\['([^']+)', '(0\d-[^']+)', '", TEXT['index.html']):
        made = {f'subjects/{folder}/{name}的本質.html', f'subjects/{folder}/README.md', f'solutions/{name}/README.md'}
        errors += [f'index.html：連到不存在的 {p}' for p in made if p not in FILESET]
        graph['index.html'] |= made | {'subjects/短片.html'}
        graph['subjects/短片.html'].add(f'subjects/{folder}/{name}的本質.html')
    steps, queue = {'README.md': 0}, ['README.md']
    for x in queue:
        for y in graph[x]:
            if y not in steps:
                steps[y] = steps[x] + 1
                queue.append(y)
    errors += [f'{f}：從 README.md 要點 {steps[f]} 步，超過 3 步' for f in MATERIALS + SOLUTIONS if steps.get(f, 0) > 3]
    readers = MATERIALS + SOLUTIONS + THINKING + PAGES + [f for f in FILES if re.match(r'exams/1.*\.pdf$|docs/.*\.md$', f)]
    errors += [f'{f}：從 README.md 點不到' for f in readers if f not in steps]
    errors += [f'{f}：沒有連到教材' for f in SOLUTIONS if not any('/教材/' in x for x in graph[f])]
    used = {x for v in graph.values() for x in v}
    errors += [f'{f}：沒有人用的圖' for f in FIGURES if f not in used]
    report(6, '走得通', errors, f'站內連結 {total:,} 條')
    return graph


# ── 第 8 條　時間夠 ───────────────────────────────────────────
def minutes(f):
    return int(re.search(r'約 (\d+) 分鐘', TEXT[f])[1])


def reading_time(t):
    """畫面上看得到的字，每分鐘 180 個。"""
    t = re.sub(r'<[^>]+>', '', re.sub(r'\]\([^)]*\)', ']', t))
    t = re.sub(r'[\s|#*`$_{}\\\-\[\]>^~]', '', re.sub(r'\\[a-zA-Z]+', 'x', t))
    return len(t) / 180


def check_time():
    errors, longest = [], 0
    for f in MATERIALS:
        real = reading_time(TEXT[f])
        longest = max(longest, real)
        if real > 12.05:
            errors.append(f'{f}：要讀 {real:.1f} 分鐘，超過 12')
        if abs(real - minutes(f)) > 3:
            errors.append(f'{f}：寫 {minutes(f)} 分鐘，實際 {real:.1f}')
    report(8, '時間夠', errors, f'最長 {longest:.1f} 分鐘，全部 {sum(map(minutes, MATERIALS))} 分鐘（週表時數要自己加）')


# ── 第 10 條　顯示正常 ────────────────────────────────────────
CODE = re.compile(r'(^```.*?^```[^\n]*$|`[^`\n]+`)', re.S | re.M)
BLOCK = re.compile(r'(?<!\\)\$\$(.+?)(?<!\\)\$\$', re.S)
INLINE = re.compile(r'(?<![\\$])\$(?!\$)((?:\\.|[^$\\\n])+)\$(?!\$)')
FORBIDDEN = {r'\\,': r'\, 改成空白', r'\\%': r'\% 改成 \text{％}', r'<': r'< 改成 \lt', r'>': r'> 改成 \gt',
             r'\\[{}]': r'\{ 改成 \lbrace', r'\\\\|&': '矩陣和分段式要放進 ```math 區塊'}


def formulas(t):
    t = CODE.sub(lambda m: '\n' if m[0].startswith('```') else 'x', t)
    return BLOCK.findall(t), BLOCK.sub('\n', t)


def check_display():
    errors, total = [], 0
    for f in MD:
        blocks, rest = formulas(TEXT[f])
        found = list(INLINE.finditer(rest))
        total += len(blocks) + len(found)
        for m in found:
            before, after = rest[m.start() - 1:m.start()], rest[m.end():m.end() + 1]
            if before not in ('', ' ', '\n', '*'):
                errors.append(f'{f}：算式的 $ 前面要空一格：{before}{m[0][:40]}')
            if after and not (after.isspace() or unicodedata.category(after)[0] in 'PSZ'):
                errors.append(f'{f}：算式的 $ 後面要空一格：{m[0][-40:]}{after}')
            if re.search(r'\}_\{.*\}_\{', m[1]):
                errors.append(f'{f}：一條算式有兩個 }}_{{，要寫成 }} _ {{：{m[0][:40]}')
        for x in blocks + [m[1] for m in found]:
            errors += [f'{f}：{why}：{x.strip()[:40]}' for p, why in FORBIDDEN.items() if re.search(p, x)]
        if re.sub(r'\\\$', '', INLINE.sub('', rest)).count('$'):
            errors.append(f'{f}：有配不成對的 $')
    smallest = 99
    for f in FIGURES:
        try:
            xml.dom.minidom.parseString(TEXT[f].encode())
        except Exception as e:
            errors.append(f'{f}：圖打不開（{e}）')
            continue
        width = float(re.search(r'viewBox="0 0 ([\d.]+)', TEXT[f])[1])
        sizes = [float(x) * 360 / width for x in re.findall(r'<text[^>]*font-size="([\d.]+)', TEXT[f])]
        smallest = min([smallest] + sizes)
        if sizes and min(sizes) < 12.95:
            errors.append(f'{f}：手機上最小的字只有 {min(sizes):.1f} px，要 13 以上')
    errors += [f'{f}：沒有放圖' for f in SOLUTIONS if not re.search(r'!\[[^\]]*\]\(圖/', TEXT[f])]
    report(10, '顯示正常', errors, f'算式 {total:,} 條，圖 {len(FIGURES)} 張、最小字 {smallest:.0f} px（網頁另跑 check_web.mjs）')


def check_github():
    """把每份 .md 送給 GitHub 轉換，看算式有沒有全部認出來。"""
    batches, size = [[]], 0
    for f in MD:
        if size + len(TEXT[f].encode()) > 120000:
            batches.append([])
            size = 0
        batches[-1].append(f)
        size += len(TEXT[f].encode())

    def send(batch):
        text = ''.join(f'\n\nQQFILE{MD.index(f)}QQ\n\n{TEXT[f]}\n' for f in batch)
        r = subprocess.run(['gh', 'api', 'markdown', '--input', '-'], capture_output=True, encoding='utf-8',
                           input=json.dumps({'text': text, 'mode': 'gfm', 'context': 'github/docs'}))
        if r.returncode:
            return [f'GitHub 沒有回應，這一批沒查到：{r.stderr.strip()[:80]}']
        parts, errors = re.split(r'QQFILE(\d+)QQ', r.stdout), []
        for i in range(1, len(parts), 2):
            f, page = MD[int(parts[i])], parts[i + 1]
            blocks, rest = formulas(TEXT[f])
            want = blocks + INLINE.findall(rest)
            got = re.findall(r'<math-renderer[^>]*>(.*?)</math-renderer>', page, re.S)
            shown = {re.sub(r'[\s$]', '', html.unescape(re.sub('<[^>]+>', '', g))) for g in got}
            errors += [f'{f}：GitHub 沒排好：{x.strip()[:60]}' for x in want if re.sub(r'\s', '', x) not in shown]
            plain = re.sub('<[^>]+>', '', re.sub(r'<(math-renderer|pre|code)\b.*?</\1>', '', page, flags=re.S))
            if plain.count('$') != len(re.findall(r'\\\$', TEXT[f])) or '**' in plain:
                errors.append(f'{f}：GitHub 頁面上看得到多餘的 $ 或 **')
        return errors

    with ThreadPoolExecutor(3) as pool:
        errors = [e for part in pool.map(send, batches) for e in part]
    report(10, 'GitHub 算式', errors, f'{len(MD)} 份 .md 實際轉換')


# ── 第 11 條　考得到 ──────────────────────────────────────────
INDEX = list(csv.DictReader(TEXT['exams/題目索引.csv'].splitlines()))
POINTS = collections.defaultdict(float)  # (科目, 年度, 題號) → 配分；小題併成一題
for r in INDEX:
    POINTS[(r['科目'], r['年度'], r['題號'][0])] += float(r['配分'])


def check_coverage():
    linked = {k for f in MATERIALS for k in re.findall(r'solutions/([^/]+)/(1\d\d)-([一二三四五六七八])\.md', TEXT[f])}
    errors, info = [], []
    for s in SUBJECTS:
        keys = [k for k in POINTS if k[0] == s]
        done = [k for k in keys if k in linked and STATUS.get(f'solutions/{s}/{k[1]}-{k[2]}.md') in ('雙模型一致', '人工核對')]
        rate = sum(POINTS[k] for k in done) / sum(POINTS[k] for k in keys)
        info.append(f'{s} {rate:.0%}')
        if rate < 0.8:
            errors.append(f'{s}：只涵蓋 {rate:.0%} 的配分，要 80%')
    report(11, '考得到', errors, '、'.join(info))


# ── 第 12 條　數字一致 ────────────────────────────────────────
def check_numbers():
    errors, readme = [], TEXT['README.md']
    home = {s: (int(a), int(b)) for s, a, b in re.findall(r"\['([^']+)', '0\d-[^']+', '[^']+', (\d+), (\d+)\]", TEXT['index.html'])}
    for s in SUBJECTS:
        total = sum(k[0] == s for k in POINTS)
        done = sum(f.startswith(f'solutions/{s}/') for f in SOLUTIONS)
        books = sum(f'-{s}/教材/' in f for f in MATERIALS)
        row = re.search(rf'\[{s}\]\([^)]+\) \|[^|]+\| (\d+) 份 \|[^|]*?(\d+)／(\d+)', readme)
        if not row or tuple(map(int, row.groups())) != (books, done, total):
            errors.append(f'README.md：{s} 應該是教材 {books} 份、詳解 {done}／{total}')
        if home.get(s) != (books, done):
            errors.append(f'index.html：{s} 應該是教材 {books} 份、詳解 {done} 題')
        guide = TEXT[next(f for f in MD if f.endswith(f'-{s}/README.md') and f.startswith('subjects/'))]
        rows, points = collections.Counter(), collections.Counter()
        for r in INDEX:
            if r['科目'] == s:
                rows[r['大綱主題']] += 1
                points[r['大綱主題']] += float(r['配分'])
        table = re.search(r'^## 頻率表\n(.*?)(?=^## )', guide, re.S | re.M)[1]
        for name, a, b in re.findall(r'^\| ([^|]+?) \| (\d+) \| (\d+) \|', table, re.M):
            if (rows[name], points[name]) != (int(a), float(b)):
                errors.append(f'{s}說明頁：頻率表「{name}」應該是 {rows[name]} 題、{points[name]:.0f} 分')
    count = collections.Counter(STATUS.get(f) for f in SOLUTIONS)
    for name in ('草稿', '雙模型一致', '人工核對'):
        m = re.search(rf'^\| {name} \|[^|]+\| (\d+) \|', readme, re.M)
        if not m or int(m[1]) != count[name]:
            errors.append(f'README.md：「{name}」應該是 {count[name]} 題')
    for title, path, m in re.findall(r'^\| \[([^\]]+)\]\((0\d-[^)]+/教材/[^)]+)\) \| (\d+) 分 \|', TEXT['subjects/教材目錄.md'], re.M):
        f = 'subjects/' + unquote(path)
        if f in TEXT and (int(m) != minutes(f) or TEXT[f].split('\n')[0] != '# ' + title):
            errors.append(f'subjects/教材目錄.md：「{title}」的標題或分鐘數和教材不同')
    report(12, '數字一致', errors, f'{len(POINTS)} 題：草稿 {count["草稿"]}、雙模型一致 {count["雙模型一致"]}、人工核對 {count["人工核對"]}')


# ── 第 13、14 條　不重複、放對地方 ─────────────────────────────
def check_places():
    owner = collections.defaultdict(set)
    for f in MATERIALS:
        for h in re.findall(r'^## (?!.*（續）)(.+)', TEXT[f], re.M):  # 標了（續）的是同一個概念的另一半
            for code in re.findall(r'\b[FCHGW]\d\d\b', h):
                owner[code].add(f)
    report(13, '不重複', [f'{c}：{len(v)} 份教材都在教' for c, v in owner.items() if len(v) > 1], f'{len(owner)} 個概念編號')
    allowed = re.compile('|'.join([
        r'(README|CONTRIBUTING|AGENTS|CLAUDE)\.md', r'LICENSE|index\.html|\.nojekyll|\.gitignore', r'site/\d\d\.jpg', r'docs/[^/]+\.md',
        r'tools/[^/]+', r'exams/(README\.md|題目索引\.csv|1\d\d/[^/]+\.pdf)', r'subjects/(教材目錄\.md|短片\.html|\w+\.js)',
        r'subjects/0\d-[^/]+/(README|必學概念|小測驗|小測驗-解答|[^/]+的本質)\.(md|html|svg)', r'subjects/0\d-[^/]+/教材/(\d-[^/]+\.md|圖/[^/]+\.svg)',
        r'subjects/0\d-[^/]+/(短片|互動|解題)/[^/]+', r'solutions/README\.md', r'solutions/[^/]+/(README|1\d\d-[一二三四五六七八])\.md',
        r'solutions/思考題/\d\d-[^/]+\.md', r'solutions/[^/]+/圖/[^/]+\.svg']))
    errors = [f'{f}：不在 docs/repo設計.md 的目錄裡' for f in FILES if not allowed.fullmatch(f)]
    plan = TEXT['docs/repo設計.md']
    errors += [f'docs/repo設計.md：沒有提到 {f}' for f in FILES if re.match(r'docs/|tools/', f) and f != 'docs/repo設計.md' and os.path.basename(f).rsplit('.', 1)[0] not in plan]
    report(14, '放對地方', errors, f'{len(FILES)} 個檔')


# ── 正在補的目標：只量，不判過或不過 ───────────────────────────
# 新的詳解固定寫「**前提檢查**」；舊的用關鍵字找，會漏算，只看方向
PREMISE = re.compile(
    r'\*\*前提檢查\*\*|(確認|檢查|驗證|回頭|核對|判斷)[^。\n]{0,40}(亞臨界|超臨界|臨界|層流|紊流|滿管|裝得滿|飽和|壅塞|choking|適用|範圍|成立|假設|前提|是不是|對不對)'
    r'|(假設|前提|條件)[^。\n]{0,30}(成立|不成立|對不對|合理|符合)|(符合|滿足)[^。\n]{0,20}(假設|前提|條件)')


def goals():
    computed = [f for f in SOLUTIONS if re.search(r'^## 驗算', TEXT[f], re.M)]
    checked = []
    for f in computed:
        t = TEXT[f]
        body = t[t.find('## 解題步驟') if '## 解題步驟' in t else t.find('\n### '):]
        checked += [f] * bool(PREMISE.search(body.split('## 給分點')[0]))
    guess = sum(bool(re.search(r'^(\*\*先猜\*\*|## 先猜)', TEXT[f], re.M)) for f in MATERIALS)
    picture = sum('](圖/' in TEXT[f] for f in MATERIALS)
    print('\n前提檢查各科：' + '、'.join(f'{s} {sum(f"/{s}/" in f for f in checked)}／{sum(f"/{s}/" in f for f in computed)}' for s in SUBJECTS))
    return {'真人核對': f'{sum(STATUS.get(f) == "人工核對" for f in SOLUTIONS)}／{len(SOLUTIONS)}',
            '教材閱讀': f'{sum(map(minutes, MATERIALS))} 分',
            '前提檢查': f'{len(checked)}／{len(computed)}', '先猜': f'{guess}／{len(MATERIALS)}', '放圖': f'{picture}／{len(MATERIALS)}'}


def record(numbers, note):
    """在 docs/進步軌跡.md 的兩張表最後各加一列；舊的列不動。"""
    lines, today = TEXT[LOG].split('\n'), datetime.date.today().isoformat()
    for key, cells in (('| 日期 | 真人核對 |', [numbers['真人核對'], numbers['教材閱讀'], note.replace('|', '／')]),
                       ('| 日期 | 前提檢查 |', [numbers['前提檢查'], numbers['先猜'], numbers['放圖']])):
        i = next((n for n, x in enumerate(lines) if x.startswith(key)), None)
        if i is None:
            sys.exit(f'{LOG} 找不到「{key}」開頭的表，沒有記。')
        while lines[i].startswith('|'):
            i += 1
        lines.insert(i, '| ' + ' | '.join([today] + cells) + ' |')
    open(LOG, 'w', encoding='utf-8').write('\n'.join(lines))


def main():
    args = sys.argv[1:]
    note = args[args.index('--record') + 1] if '--record' in args and args[-1] != '--record' else None
    if '--record' in args and not note:
        sys.exit('--record 後面要寫一句這次做了什麼')
    check_status()
    check_privacy()
    check_links()
    check_time()
    check_display()
    if '--github' in args:
        check_github()
    check_coverage()
    check_numbers()
    check_places()
    failed = 0
    for number, name, errors, info in RESULTS:
        failed += bool(errors)
        print(f'第 {number:>2} 條　{name}　{"不過" if errors else "過"}　{info}')
        for e in errors[:12]:
            print('　　－', e)
        if len(errors) > 12:
            print(f'　　－ 還有 {len(errors) - 12} 處')
    numbers = goals()
    print('正在追的數字：' + '｜'.join(f'{k} {v}' for k, v in numbers.items()))
    if note and failed:
        sys.exit('有不過的，先修好再記。')
    if note:
        record(numbers, note)
        print(f'已在 {LOG} 加一列。')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
