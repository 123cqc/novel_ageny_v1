import os
import sqlite3
import json
import openai

DEFAULT_MODEL = "deepseek-chat"  # 通用对话/写作；推理可用 deepseek-reasoner
# 兼容正确拼写，以及本机已存在的误拼 DEEKSEEP_API_KEY
_API_KEY_ENV_NAMES = ("deepseek_api_key", "DEEPSEEK_API_KEY", "DEEKSEEP_API_KEY")
DB_FILE = "novel.db"

# 正文文风约束：需求要求强制加入正文生成 Prompt
STYLE_CONSTRAINT = "请用简洁冷峻的文风，多用白描，少用花哨比喻，节奏紧凑。"

_client = None


class GoBack(Exception):
    """用户在任意 input() 环节输入 b 时抛出，用于返回上一步重新选择。"""


def _get_deepseek_api_key():
    """从环境变量读取 DeepSeek Key，找不到时返回 None。"""
    for name in _API_KEY_ENV_NAMES:
        value = os.environ.get(name)
        if value:
            return value.strip()
    return None


def _get_client():
    """延迟创建 OpenAI 兼容客户端。导入文件时即使没读到 Key 也不会立刻崩溃。"""
    global _client
    if _client is not None:
        return _client

    api_key = _get_deepseek_api_key()
    if not api_key:
        raise RuntimeError(
            "未检测到 DeepSeek API Key。请在系统环境变量中配置 deepseek_api_key "
            "（当前本机实际变量名是 DEEKSEEP_API_KEY，脚本已兼容这个名字）。"
            "改完环境变量后需要新开一个终端再运行。"
        )

    _client = openai.OpenAI(
        api_key=api_key,
        base_url="https://api.deepseek.com",
    )
    return _client

# 1. 初始化数据库（升级版：增加书本ID，独立隔离设定）
def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    # 书本表
    cursor.execute('''CREATE TABLE IF NOT EXISTS books (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        title TEXT, 
        outline TEXT
    )''')
    # 设定表（加上了 book_id，这样不同书就不串味了）
    cursor.execute('''CREATE TABLE IF NOT EXISTS settings (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        book_id INTEGER, 
        category TEXT, 
        content TEXT
    )''')
    # 👇 新增：章节历史表（用来存摘要，作为长记忆）
    cursor.execute('''CREATE TABLE IF NOT EXISTS chapters (
        id INTEGER PRIMARY KEY AUTOINCREMENT, 
        book_id INTEGER, 
        chapter_num INTEGER, 
        summary TEXT,
        content TEXT
    )''')
    # 旧库可能没有 content 字段，补一列，避免写入第一章正文时报错
    cursor.execute("PRAGMA table_info(chapters)")
    chapter_cols = [row[1] for row in cursor.fetchall()]
    if "content" not in chapter_cols:
        cursor.execute("ALTER TABLE chapters ADD COLUMN content TEXT")
    conn.commit()
    conn.close()

# 获取某本书的所有设定
def get_settings(book_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT category, content FROM settings WHERE book_id = ?", (book_id,))
    rows = cursor.fetchall()
    conn.close()
    return "\n".join([f"{row[0]}: {row[1]}" for row in rows])

# 查询 books 表全部书籍，附带已写章数，供启动时的书籍菜单使用
def get_all_books():
    """返回 [(id, title, 已写章数), ...]，按 id 排序。"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT b.id, b.title,
               (SELECT COUNT(*) FROM chapters c WHERE c.book_id = b.id) AS written
        FROM books b
        ORDER BY b.id
        """
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


def get_book(book_id):
    """返回单本书信息 dict：{"id", "title", "written"}，找不到返回 None。"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT b.id, b.title,
               (SELECT COUNT(*) FROM chapters c WHERE c.book_id = b.id) AS written
        FROM books b
        WHERE b.id = ?
        """,
        (book_id,),
    )
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    return {"id": row[0], "title": row[1], "written": row[2]}


def get_latest_chapter_num(book_id):
    """查出某本书已写入的最大章号。还没有章节时返回 0。"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT MAX(chapter_num) FROM chapters WHERE book_id = ?",
        (book_id,),
    )
    row = cursor.fetchone()
    conn.close()
    return int(row[0] or 0)

# 👇 核心魔法：让 AI 阅读刚写的正文，自动提取重要设定和剧情摘要
def extract_and_summarize(book_id, chapter_text, chapter_num):
    print("🧠 正在提取核心设定并压缩记忆...")
    
    prompt = f"""
    请阅读以下小说章节正文，完成两个任务：
    1. 【剧情摘要】：用 100 字以内概括本章核心剧情，方便后续写作接续。
    2. 【实体提取】：提取本章新出现的重要设定（包括：新出场人物、新获得法宝、关键伏笔、主角境界变化）。以 JSON 列表输出，例如：[{{"category": "法宝", "content": "灭世黑莲，藏在丹田"}}]。如果没有任何新设定，返回空列表 []。
    
    【正文】
    {chapter_text}
    
    请严格按以下 JSON 格式输出：
    {{"summary": "这里写摘要", "new_settings": [{{"category": "类型", "content": "内容"}}]}}
    """
    
    try:
        result_text = _call_llm(prompt, temperature=0.1, max_tokens=1024)
    except Exception as e:
        print(f"⚠️ 提取失败，模型未返回有效内容: {e}")
        return ""

    try:
        # 清理可能带上的 markdown 反引号
        if result_text.startswith("```json"):
            result_text = result_text[7:]
        if result_text.endswith("```"):
            result_text = result_text[:-3]
        result_text = result_text.strip()
        
        data = json.loads(result_text)
        
        # 存摘要
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute("INSERT INTO chapters (book_id, chapter_num, summary) VALUES (?, ?, ?)", (book_id, chapter_num, data["summary"]))
        
        # 存新提取的设定
        for item in data["new_settings"]:
            cursor.execute("INSERT INTO settings (book_id, category, content) VALUES (?, ?, ?)", (book_id, item["category"], item["content"]))
        
        conn.commit()
        conn.close()
        print("✅ 记忆已更新！新增设定：", data["new_settings"])
        return data["summary"]
    except Exception as e:
        print(f"⚠️ JSON 解析失败，跳过更新记忆: {e}")
        print(f"原始输出内容: {result_text}") # 方便你排查问题
        return ""
       
# 获取上一章的摘要和核心设定
def get_writing_context(book_id, current_chapter):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    # 取上一章的摘要
    cursor.execute("SELECT summary FROM chapters WHERE book_id = ? AND chapter_num = ?", (book_id, current_chapter - 1))
    last_summary = cursor.fetchone()
    conn.close()
    
    history_context = f"上一章剧情摘要：{last_summary[0]}\n" if last_summary else ""
    settings_context = get_settings(book_id)
    return history_context, settings_context

def chat_with_user():
    print("\n💬 欢迎进入灵感聊天室！请告诉我你的小说想法（输入 'end' 结束聊天）。")
    chat_history = []
    while True:
        user_input = input("\n你: ")
        if user_input == "end":
            break
        chat_history.append(user_input)
        
        # 纯粹为了聊天，不要求它输出 JSON
        prompt = f"你是一个专业的小说策划编辑。根据用户的想法，与他探讨小说设定。用户说：{user_input}"
        print(f"编辑: {_call_llm(prompt, temperature=0.7, max_tokens=2048)}")
        
    return "\n".join(chat_history) # 把聊过的所有内容拼成一大段文字返回

# 👇 全新的提取函数：根据聊天记录，一次性提取所有设定
def extract_all_settings(book_id, chat_text):
    print("\n🧠 正在从聊天记录中提取核心设定...")
    prompt = f"""
    请阅读以下聊天记录，提取出小说最核心的设定（世界观、主角、金手指），以 JSON 列表输出，格式如：[{{"category": "世界观", "content": "废土"}}]。
    聊天记录：{chat_text}
    """
    try:
        reply = _call_llm(prompt, temperature=0.2, max_tokens=2048)
    except Exception as e:
        print(f"⚠️ 提取失败，跳过。调用异常: {e}")
        return []
    
    import re
    try:
        json_str = re.search(r'\[.*\]', reply, re.DOTALL).group()
        settings = json.loads(json_str)
        
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        for item in settings:
            cursor.execute("INSERT INTO settings (book_id, category, content) VALUES (?, ?, ?)", (book_id, item["category"], item["content"]))
        conn.commit()
        conn.close()
        print(f"✅ 成功提取设定：{settings}")
        return settings
    except Exception as e:
        print(f"⚠️ 提取失败，跳过。模型原始返回: {reply}")
        return []


def _call_llm(prompt, model=DEFAULT_MODEL, temperature=0.7, max_tokens=2048):
    """调用 DeepSeek（OpenAI 兼容格式）生成文本。"""
    response = _get_client().chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=temperature,
        max_tokens=max_tokens,
    )
    text = (response.choices[0].message.content or "").strip()
    if not text:
        raise RuntimeError(f"大模型未返回有效内容。原始返回: {response}")
    return text


def _safe_filename(name):
    """把书名里不能当文件名的字符替换掉，避免 Windows 保存失败。"""
    bad_chars = '\\/:*?"<>|\n\r\t'
    cleaned = "".join("_" if ch in bad_chars else ch for ch in (name or "untitled"))
    return cleaned.strip() or "untitled"


# ============ 交互输入辅助（统一 b 反悔机制） ============
def _ask(prompt):
    """读取单行输入；输入 b 抛出 GoBack，返回上一步。"""
    value = input(prompt).strip()
    if value.lower() == "b":
        raise GoBack()
    return value


def _ask_choice(prompt, valid):
    """只接受 valid 中选项的单行输入；b 抛出 GoBack。"""
    while True:
        value = _ask(prompt)
        if value in valid:
            return value
        print(f"请输入有效选项：{'/'.join(valid)}。")


def _read_multiline(prompt):
    """
    读取多行文本，单独一行 END 结束。
    第一行输入 b 视为取消，返回 None（由调用方决定回到哪一步）。
    """
    print(prompt)
    lines = []
    while True:
        line = input()
        if line.strip() == "END":
            break
        if not lines and line.strip().lower() == "b":
            return None
        lines.append(line)
    return "\n".join(lines).strip()


# ============ 细纲 / 正文 / 润色 生成 ============
def generate_detailed_outline(book, chapter_num):
    """生成第 chapter_num 章的详细细纲（约 300 字，含起承转合）。"""
    book_id = book["id"]
    title = book["title"]
    chapter_label = f"第{chapter_num}章"

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT outline FROM books WHERE id = ?", (book_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise ValueError(f"找不到 id={book_id} 的书。")

    outline = row[0]
    if not outline or outline.strip() in ("", "待完善"):
        raise ValueError(f"《{title}》还没有可用的总大纲，请先完成设定提取和大纲生成。")

    history_context, settings_text = get_writing_context(book_id, chapter_num)
    if not settings_text.strip():
        raise ValueError(f"《{title}》的 settings 表为空，请先提取核心设定。")

    prompt = f"""你是资深网文主编。请【严格】依据下面的【全书总大纲】和【核心设定】，只写【{chapter_label}】的详细细纲。

硬性要求：
1. 全文大约 300 字（可在 280～350 字之间）。
2. 必须有清晰的起、承、转、合，并在细纲里用「【起】【承】【转】【合】」四段标出。
3. 只写{chapter_label}发生的事，不要提前剧透后续大卷高潮。
4. 人物、世界观、金手指必须和【核心设定】一致，不得另起炉灶。
5. 直接输出细纲正文，不要前言、不要 Markdown 标题。
{history_context}

【全书总大纲】
{outline}

【核心设定】
{settings_text}
"""

    print(f"🧠 正在生成{chapter_label}详细细纲...")
    return _call_llm(prompt, temperature=0.6, max_tokens=1024)


def generate_chapter_content(book, chapter_num, detailed_outline):
    """根据确认后的细纲生成第 chapter_num 章正文（约 3000 字）。"""
    book_id = book["id"]
    chapter_label = f"第{chapter_num}章"
    next_chapter_label = f"第{chapter_num + 1}章"

    history_context, settings_text = get_writing_context(book_id, chapter_num)
    if not settings_text.strip():
        raise ValueError(f"《{book['title']}》的 settings 表为空，请先提取核心设定。")

    prompt = f"""你是网文签约作者。请【严格】根据【{chapter_label}详细细纲】和【核心设定】，撰写{chapter_label}完整正文。

硬性要求：
1. 篇幅大约 3000 字（可在 2800～3200 字之间），不要写成提纲或摘要。
2. 必须落实细纲里的起承转合，情节顺序不得擅自改写。
3. 人物性格、能力、世界观必须符合【核心设定】，专有名词保持一致。
4. 以场景、动作、对话推进，少空讲设定；结尾留下自然悬念，方便接{next_chapter_label}。
5. {STYLE_CONSTRAINT}
6. 直接输出小说正文，不要「{chapter_label}」以外的作者注、字数统计或细纲复述。
{history_context}

【{chapter_label}详细细纲】
{detailed_outline}

【核心设定】
{settings_text}
"""

    print(f"\n🧠 正在生成{chapter_label}正文（约 3000 字，可能需要一会儿）...")
    return _call_llm(prompt, temperature=0.8, max_tokens=8192)


def polish_draft(book, chapter_num, detailed_outline, draft):
    """用户提交草稿后，调用大模型按既定文风润色。"""
    book_id = book["id"]
    chapter_label = f"第{chapter_num}章"
    history_context, settings_text = get_writing_context(book_id, chapter_num)

    prompt = f"""你是资深网文编辑。请对下面这份【{chapter_label}】草稿进行润色，使其达到可发布水准。

硬性要求：
1. 保留原草稿的剧情走向、人物关系与关键情节，不得擅自增删主要事件。
2. 修正语病与冗余，理顺节奏，让动作与对话更自然。
3. {STYLE_CONSTRAINT}
4. 直接输出润色后的完整正文，不要解释、不要输出修改说明或字数统计。
{history_context}

【本章细纲】
{detailed_outline}

【核心设定】
{settings_text}

【待润色草稿】
{draft}
"""

    print("✍️ 正在按你提供的草稿进行润色...")
    return _call_llm(prompt, temperature=0.7, max_tokens=8192)


def save_chapter_result(book, chapter_num, detailed_outline, chapter_content):
    """保存到 Markdown 文件与 chapters 表（已存在则覆盖）。"""
    book_id = book["id"]
    title = book["title"]
    chapter_label = f"第{chapter_num}章"

    output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chapters_output")
    os.makedirs(output_dir, exist_ok=True)
    md_path = os.path.join(
        output_dir,
        f"book_{book_id}_ch{chapter_num}_{_safe_filename(title)}.md",
    )
    md_text = (
        f"# {title} · {chapter_label}\n\n"
        f"## 详细细纲\n\n{detailed_outline}\n\n"
        f"## 正文\n\n{chapter_content}\n"
    )
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_text)
    print(f"\n💾 Markdown 已保存：{md_path}")

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id FROM chapters WHERE book_id = ? AND chapter_num = ?",
        (book_id, chapter_num),
    )
    if cursor.fetchone():
        cursor.execute(
            "UPDATE chapters SET summary = ?, content = ? WHERE book_id = ? AND chapter_num = ?",
            (detailed_outline, chapter_content, book_id, chapter_num),
        )
    else:
        cursor.execute(
            "INSERT INTO chapters (book_id, chapter_num, summary, content) VALUES (?, ?, ?, ?)",
            (book_id, chapter_num, detailed_outline, chapter_content),
        )
    conn.commit()
    conn.close()
    print(f"✅ 已写入数据库 chapters 表（chapter_num={chapter_num}；summary=细纲，content=正文）")
    return md_path


# ============ 渐进式干预（Human-in-the-loop）主流程 ============
_STEP_CHAPTER = "chapter"
_STEP_OUTLINE = "outline"
_STEP_CONTENT = "content"
_STEP_SAVE = "save"


def choose_chapter(book):
    """让用户选择/确认要写的章号；输入 b 返回上一步。"""
    latest = get_latest_chapter_num(book["id"])
    default_chapter = latest + 1
    print(f"\n已选择《{book['title']}》，已写 {book['written']} 章，最新章节为第 {latest} 章。")
    while True:
        raw = _ask(f"请输入要生成的章号（直接回车使用默认第 {default_chapter} 章；输入 b 返回上一步）：")
        if raw == "":
            return default_chapter
        try:
            num = int(raw)
        except ValueError:
            print("章号无效，请输入一个正整数。")
            continue
        if num < 1:
            print("章号必须大于等于 1。")
            continue
        return num


def _reset_chapter_products(ctx):
    """换章后，之前生成的大纲与正文全部作废。"""
    ctx["ai_outline"] = None
    ctx["outline"] = None
    ctx["ai_content"] = None
    ctx["content"] = None


def _previous_step(step, ctx):
    """根据当前步骤推断上一步；返回 None 表示已无上一步（回到主菜单）。"""
    if step == _STEP_CONTENT:
        return _STEP_OUTLINE
    if step == _STEP_OUTLINE:
        return _STEP_CHAPTER if ctx["chapter_from_menu"] else None
    return None  # _STEP_CHAPTER 的上一步就是主菜单的书单


def _handle_outline_step(ctx):
    """生成细纲 → 打印 → 让用户决定直接使用或自行输入。"""
    book, chapter_num = ctx["book"], ctx["chapter_num"]

    if ctx["ai_outline"] is None:
        ctx["ai_outline"] = generate_detailed_outline(book, chapter_num)

    print(f"\n=== 📝 第{chapter_num}章详细细纲 ===")
    print(ctx["ai_outline"])

    while True:
        choice = _ask_choice(
            "请选择：[1] 满意，直接使用   [2] 不满意，我来写/改细纲（输入 b 返回上一步）：",
            ("1", "2"),
        )
        if choice == "1":
            ctx["outline"] = ctx["ai_outline"]
            return

        custom = _read_multiline("请输入你的细纲（单独一行 END 结束；输入 b 返回上一步）：")
        if custom is None:
            continue  # 取消输入，回到 [1]/[2] 选择
        if not custom:
            print("细纲为空，请重新选择。")
            continue

        print("\n=== 📝 将使用你提供的细纲 ===")
        print(custom)
        ctx["outline"] = custom
        ctx["ai_content"] = None  # 细纲变了，正文需要重新生成
        ctx["content"] = None
        return


def _handle_content_step(ctx):
    """生成正文 → 打印 → 让用户决定直接保存或自行改写草稿后润色。"""
    book, chapter_num = ctx["book"], ctx["chapter_num"]

    if ctx["ai_content"] is None:
        ctx["ai_content"] = generate_chapter_content(book, chapter_num, ctx["outline"])

    print(f"\n=== 📖 第{chapter_num}章正文 ===")
    print(ctx["ai_content"])

    while True:
        choice = _ask_choice(
            "请选择：[1] 满意，保存   [2] 不满意，我来改写草稿，你帮我润色（输入 b 返回上一步）：",
            ("1", "2"),
        )
        if choice == "1":
            ctx["content"] = ctx["ai_content"]
            return

        draft = _read_multiline("请输入你的草稿（单独一行 END 结束；输入 b 返回上一步）：")
        if draft is None:
            continue  # 取消输入，回到 [1]/[2] 选择
        if not draft:
            print("草稿为空，请重新选择。")
            continue

        polished = polish_draft(book, chapter_num, ctx["outline"], draft)
        print(f"\n=== ✨ 第{chapter_num}章润色后正文 ===")
        print(polished)
        ctx["content"] = polished
        return


def run_writing_flow(book, chapter_num=None):
    """
    渐进式干预写作主流程。

    - 细纲 →（用户确认/改写）→ 正文 →（用户确认/改写润色）→ 保存。
    - 任意 input() 环节输入 b，返回上一步重新选择。
    - chapter_num 为 None 时先让用户选章；给定章号时（如新建后写第 1 章）直接进入细纲。
    """
    ctx = {
        "book": book,
        "chapter_num": chapter_num,
        "chapter_from_menu": chapter_num is None,
        "ai_outline": None,
        "outline": None,
        "ai_content": None,
        "content": None,
    }
    step = _STEP_CHAPTER if chapter_num is None else _STEP_OUTLINE

    while True:
        try:
            if step == _STEP_CHAPTER:
                ctx["chapter_num"] = choose_chapter(ctx["book"])
                ctx["chapter_from_menu"] = True
                _reset_chapter_products(ctx)
                step = _STEP_OUTLINE

            elif step == _STEP_OUTLINE:
                _handle_outline_step(ctx)
                step = _STEP_CONTENT

            elif step == _STEP_CONTENT:
                _handle_content_step(ctx)
                step = _STEP_SAVE

            elif step == _STEP_SAVE:
                save_chapter_result(ctx["book"], ctx["chapter_num"], ctx["outline"], ctx["content"])
                print(f"\n🎉 《{ctx['book']['title']}》第{ctx['chapter_num']}章已完成并保存。")
                return {
                    "book_id": ctx["book"]["id"],
                    "chapter_num": ctx["chapter_num"],
                    "title": ctx["book"]["title"],
                    "detailed_outline": ctx["outline"],
                    "chapter_content": ctx["content"],
                }

        except GoBack:
            prev = _previous_step(step, ctx)
            if prev is None:
                raise  # 已是本流程第一步，交给主菜单处理
            # 回退时作废下游产物
            ctx["ai_content"] = None
            ctx["content"] = None
            if prev == _STEP_CHAPTER:
                ctx["chapter_num"] = None
                ctx["chapter_from_menu"] = True
                ctx["ai_outline"] = None
                ctx["outline"] = None
            elif prev == _STEP_OUTLINE:
                ctx["outline"] = None  # 保留 ai_outline，供用户重新确认/修改
            step = prev


# ============ 新建书籍流程 ============
def create_new_book_flow():
    """新建书籍 → 聊天提取设定 → 生成全书总大纲 → 写第 1 章（走 HITL 流程）。"""
    title = _ask("请输入书名（输入 b 返回主菜单）：")
    if not title:
        print("书名不能为空。")
        return

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO books (title, outline) VALUES (?, ?)", (title, "待完善"))
    book_id = cursor.lastrowid
    conn.commit()
    conn.close()
    print(f"✅ 创建新书：《{title}》，ID: {book_id}")

    chat_history_text = chat_with_user()
    extract_all_settings(book_id, chat_history_text)

    print("\n🧠 正在整合你的设定，生成全书总大纲...")
    all_settings = get_settings(book_id)
    outline_prompt = f"""
    你是一个资深小说主编。请【严格】基于以下小说设定和聊天记录，写一份约 5000 字的【全书总大纲】。
    绝对不允许脱离设定，绝对不允许出现其他无关题材！
    
    【设定】：
    {all_settings}
    
    【聊天记录】：
    {chat_history_text}
    """
    final_outline = _call_llm(outline_prompt, temperature=0.7, max_tokens=8192)

    print("\n=== 📜 全书总大纲 ===")
    print(final_outline)

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("UPDATE books SET outline = ? WHERE id = ?", (final_outline, book_id))
    conn.commit()
    conn.close()
    print("✅ 总大纲已入库。接下来生成第 1 章。")

    book = get_book(book_id) or {"id": book_id, "title": title, "written": 0}
    run_writing_flow(book, chapter_num=1)


# =========== 主程序入口 ===========
def main():
    init_db()

    while True:
        print("\n=== 📚 小说创作 Agent ===")
        books = get_all_books()
        if books:
            print("请选择要续写的书（输入序号）：")
            for i, (bid, title, written) in enumerate(books, start=1):
                print(f"  {i}. {title} - 已写 {written} 章")
        else:
            print("（books 表里还没有任何书）")
        print("  n. 新建书籍")
        print("  q. 退出")

        raw = input("请输入序号或指令: ").strip().lower()

        if raw in ("q", "quit", "exit"):
            print("再见。")
            break

        if raw == "n":
            try:
                create_new_book_flow()
            except GoBack:
                print("已取消，返回主菜单。")
            except Exception as e:
                print(f"⚠️ 新建书籍流程出错：{e}")
            continue

        if raw == "b" or raw == "":
            # 主菜单已是第一步，没有更上一步
            continue

        if not books:
            print("没有可选的书，请先按 n 新建。")
            continue

        try:
            idx = int(raw)
        except ValueError:
            print("无效输入，请输入序号、n 或 q。")
            continue

        if not (1 <= idx <= len(books)):
            print(f"序号超出范围（1-{len(books)}）。")
            continue

        bid, title, written = books[idx - 1]
        book = {"id": bid, "title": title, "written": written}
        try:
            run_writing_flow(book)
        except GoBack:
            print("已返回主菜单。")
        except Exception as e:
            print(f"⚠️ 写作流程出错：{e}")


if __name__ == "__main__":
    main()
