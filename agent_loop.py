import os
import json
import openai
import dashscope

# 初始化客户端
client = openai.OpenAI(
    api_key=os.environ.get("DASHSCOPE_API_KEY"),
    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
)

# 1. 定义两个本地工具
def search_novel_setting(query: str) -> str:
    # 假装这是你的 RAG 检索，这里直接返回固定的假数据方便测试
    return "查询失败"

def read_local_file(file_path: str) -> str:
    # 假装我们去读了一个草稿
    return "第一章草稿：陈仟城站在测武石前，一拳轰出，石面炸裂，全场震惊！"

# 2. 定义工具说明书（告诉大模型我们有两个工具）
tools = [
    {
        "type": "function",
        "function": {
            "name": "search_novel_setting",
            "description": "检索小说的设定（主角、世界观、金手指、伏笔）。",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "要检索的内容关键词"}},
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_local_file",
            "description": "读取本地的小说草稿或设定文件。",
            "parameters": {
                "type": "object",
                "properties": {"file_path": {"type": "string", "description": "文件路径"}},
                "required": ["file_path"]
            }
        }
    }
]

# 3. 开始对话
messages = [
    {"role": "system", "content": "你是一个小说创作助手，请根据用户需求，自主决定调用哪个工具。"},
    {"role": "user", "content": "帮我查一下主角的金手指是什么？"}
]

# ================= 核心 Agent 循环 =================
MAX_ITERATIONS = 5 # 👈 防止大模型无限瞎调的死循环保险
iteration = 0

while iteration < MAX_ITERATIONS:
    iteration += 1
    print(f"\n--- 🧠 Agent 思考中 (第 {iteration} 轮) ---")
    
    try:
        # 请求大模型
        response = client.chat.completions.create(
            model="qwen-plus",
            messages=messages,
            tools=tools,
            temperature=0.1
        )
        message = response.choices[0].message
        messages.append(message) # 把模型的思考加入记忆

        # 如果模型没有调用工具，说明它思考完了，给出了最终回答
        if not message.tool_calls:
            print("\n=== 🤖 Agent 最终回答 ===")
            print(message.content)
            break # 结束循环
            
        # 如果调用了工具
        for tool_call in message.tool_calls:
            function_name = tool_call.function.name
            arguments = json.loads(tool_call.function.arguments)
            print(f"🔧 决定调用: {function_name}, 参数: {arguments}")
            
            result = ""
            # 👇 容错处理：如果大模型瞎编了一个函数名
            if function_name == "search_novel_setting":
                result = search_novel_setting(arguments["query"])
            elif function_name == "read_local_file":
                result = read_local_file(arguments["file_path"])
            else:
                # 大模型选错工具了，我们给它一个友好的报错提示
                result = f"报错：系统中没有名为 '{function_name}' 的工具，请检查工具名称。"
                
            print(f"📄 工具执行结果: {result}")
            
            # 把结果塞回给大模型
            messages.append({
                "role": "tool",
                "content": result,
                "tool_call_id": tool_call.id
            })
            
    except Exception as e:
        print(f"💥 发生系统级异常: {e}")
        break
else:
    print("\n⚠️ 警告：Agent 循环次数超限，强制终止（防止死循环烧钱）。")