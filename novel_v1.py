import os
import sqlite3
import json
import openai

DEFAULT_MODEL = "deepseek-chat"  # 通用对话/写作；推理可用 deepseek-reasoner
# 兼容正确拼写，以及本机已存在的误拼 DEEKSEEP_API_KEY
_API_KEY_ENV_NAMES = ("deepseek_api_key", "DEEPSEEK_API_KEY", "DEEKSEEP_API_KEY")
DB_FILE = "novel.db"

_client = None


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
        
    return "\\n".join(chat_history) # 把聊过的所有内容拼成一大段文字返回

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


def find_book_by_title(title):
    """按书名查找 books 记录。精确匹配优先，找不到再用模糊匹配。"""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, title, outline FROM books WHERE title = ?", (title,))
    rows = cursor.fetchall()
    if not rows:
        cursor.execute(
            "SELECT id, title, outline FROM books WHERE title LIKE ?",
            (f"%{title}%",),
        )
        rows = cursor.fetchall()
    conn.close()
    return rows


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


def confirm_or_edit_outline(ai_outline):
    """生成细纲后询问用户：直接用 AI 细纲，或自己输入一份。"""
    choice = input("是否直接使用 AI 的细纲？(Y/N) ").strip().lower()
    if choice in ("n", "no", "否"):
        print("请输入你的细纲（输入单独一行 END 结束）：")
        lines = []
        while True:
            line = input()
            if line.strip() == "END":
                break
            lines.append(line)
        custom = "\n".join(lines).strip()
        if not custom:
            print("未输入内容，仍使用 AI 细纲。")
            return ai_outline
        print("\n=== 将使用你提供的细纲 ===")
        print(custom)
        return custom
    return ai_outline


def create_new_book_flow():
    """菜单 1：新建书籍 → 聊天提取设定 → 生成全书总大纲 → 写第 1 章。"""
    title = input("请输入书名: ").strip()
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

    generate_outline_and_chapter(book_id, 1)


def continue_existing_book_flow():
    """菜单 2：按书名查找 book_id 和最新章节，续写下一批。"""
    title = input("请输入要续写的书名: ").strip()
    if not title:
        print("书名不能为空。")
        return

    rows = find_book_by_title(title)
    if not rows:
        print(f"数据库里找不到书名包含「{title}」的书。")
        return

    if len(rows) == 1:
        book_id, found_title, _outline = rows[0]
    else:
        print("找到多本同名/相近的书，请选择：")
        for i, (bid, t, _) in enumerate(rows, start=1):
            latest = get_latest_chapter_num(bid)
            print(f"  {i}. 《{t}》  id={bid}  已写到第 {latest} 章")
        pick = input("请输入序号: ").strip()
        try:
            idx = int(pick) - 1
            book_id, found_title, _outline = rows[idx]
        except (ValueError, IndexError):
            print("序号无效。")
            return

    latest = get_latest_chapter_num(book_id)
    next_chapter = latest + 1
    print(f"\n找到书籍：《{found_title}》，book_id={book_id}，最新章节数={latest}")
    print(f"即将生成第 {next_chapter} 章。")
    confirm = input(f"直接生成第 {next_chapter} 章？(Y/N，选 N 可改章号) ").strip().lower()
    if confirm in ("n", "no", "否"):
        raw = input("请输入要生成的章号: ").strip()
        try:
            next_chapter = int(raw)
        except ValueError:
            print("章号无效。")
            return

    generate_outline_and_chapter(book_id, next_chapter)


def generate_outline_and_chapter(book_id, chapter_num):
    """
    根据已入库的总大纲 + 核心设定，生成指定章节的详细细纲和正文。

    参数：
        book_id: 书籍 ID
        chapter_num: 要生成的章号（例如 1 表示第1章）

    流程：
    1. 从 books 表读取总大纲
    2. 从 settings 表读取该书全部核心设定
    3. 调用大模型生成该章细纲（约 300 字，带起承转合）
    4. 再调用大模型，用细纲 + 设定生成该章正文（约 3000 字）
    5. 同时保存到 Markdown 文件 和 chapters 表（含 chapter_num）
    """
    chapter_num = int(chapter_num)
    if chapter_num < 1:
        raise ValueError("chapter_num 必须是大于等于 1 的整数。")

    chapter_label = f"第{chapter_num}章"  # 动态章节名，例如 第1章、第2章
    next_chapter_label = f"第{chapter_num + 1}章"

    init_db()  # 确保表结构存在（含 chapters.content 字段）

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # ---------- 第 1 步：查出这本书的总大纲 ----------
    cursor.execute("SELECT id, title, outline FROM books WHERE id = ?", (book_id,))
    book_row = cursor.fetchone()
    if not book_row:
        conn.close()
        raise ValueError(f"找不到 book_id={book_id} 的书，请先创建书籍并写入大纲。")

    _, title, outline = book_row
    if not outline or outline.strip() in ("", "待完善"):
        conn.close()
        raise ValueError(f"《{title}》(id={book_id}) 还没有可用的总大纲，请先完成设定提取和大纲生成。")

    conn.close()

    # ---------- 第 2 步：查出所有核心设定（以及上一章摘要，方便接续） ----------
    # 复用已有函数，格式是「类型: 内容」，每条一行
    history_context, settings_text = get_writing_context(book_id, chapter_num)
    if not settings_text.strip():
        raise ValueError(f"《{title}》(id={book_id}) 的 settings 表为空，请先提取核心设定。")

    print(f"\n📖 开始为《{title}》(id={book_id}) 生成{chapter_label}细纲与正文...")
    print("—— 已读取总大纲与核心设定 ——")

    # ---------- 第 3 步：生成该章详细细纲（约 300 字，起承转合） ----------
    outline_prompt = f"""你是资深网文主编。请【严格】依据下面的【全书总大纲】和【核心设定】，只写【{chapter_label}】的详细细纲。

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
    detailed_outline = _call_llm(
        outline_prompt,
        temperature=0.6,
        max_tokens=1024,
    )
    print(f"\n=== {chapter_label}详细细纲 ===")
    print(detailed_outline)

    # ---------- 细纲确认：可直接用 AI 稿，也可换成用户自己的细纲 ----------
    detailed_outline = confirm_or_edit_outline(detailed_outline)

    # ---------- 第 4 步：根据细纲 + 设定生成该章正文（约 3000 字） ----------
    chapter_prompt = f"""你是网文签约作者。请【严格】根据【{chapter_label}详细细纲】和【核心设定】，撰写{chapter_label}完整正文。

硬性要求：
1. 篇幅大约 3000 字（可在 2800～3200 字之间），不要写成提纲或摘要。
2. 必须落实细纲里的起承转合，情节顺序不得擅自改写。
3. 人物性格、能力、世界观必须符合【核心设定】，专有名词保持一致。
4. 以场景、动作、对话推进，少空讲设定；结尾留下自然悬念，方便接{next_chapter_label}。
5. 语言简洁冷峻，多用白描，少用比喻，节奏紧凑。
6. 直接输出小说正文，不要「{chapter_label}」以外的作者注、字数统计或细纲复述。
{history_context}

【{chapter_label}详细细纲】
{detailed_outline}

【核心设定】
{settings_text}
"""

    print(f"\n🧠 正在生成{chapter_label}正文（约 3000 字，可能需要一会儿）...")
    chapter_content = _call_llm(
        chapter_prompt,
        temperature=0.8,
        max_tokens=8192,  # 中文 3000 字需要足够的生成额度
    )
    print(f"\n=== {chapter_label}正文（预览前 200 字） ===")
    print(chapter_content[:200] + ("..." if len(chapter_content) > 200 else ""))
    print(f"（正文实际约 {len(chapter_content)} 字）")

    # ---------- 第 5 步：保存到 Markdown 文件 + chapters 表 ----------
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
    # 该章已存在则覆盖，避免重复插入；chapter_num 一并写入 chapters 表
    cursor.execute(
        "SELECT id FROM chapters WHERE book_id = ? AND chapter_num = ?",
        (book_id, chapter_num),
    )
    existing = cursor.fetchone()
    if existing:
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

    return {
        "book_id": book_id,
        "chapter_num": chapter_num,
        "title": title,
        "detailed_outline": detailed_outline,
        "chapter_content": chapter_content,
        "markdown_path": md_path,
    }


# =========== 主程序入口 ===========
if __name__ == "__main__":
    init_db()
    print("=== 📚 小说创作 Agent ===")
    print("1. 新建书籍")
    print("2. 续写已有书籍")
    choice = input("请选择（1/2）: ").strip()

    if choice == "1":
        create_new_book_flow()
    elif choice == "2":
        continue_existing_book_flow()
    else:
        print("无效选项，请输入 1 或 2。")