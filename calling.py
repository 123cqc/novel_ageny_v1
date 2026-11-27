import os
import openai
import json

client = openai.OpenAI(
    api_key=os.environ.get("DASHSCOPE_API_KEY"),
    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
)

# 1. 你的本地工具函数（真正干活的“手脚”）
def read_novel_setting(file_path: str) -> str:
    """读取本地的小说设定文件"""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"读取失败: {e}"

# 2. 定义工具说明书（递给大模型的“说明书”）
tools = [
    {
        "type": "function",
        "function": {
            "name": "read_novel_setting",
            "description": "读取本地的小说设定文件，获取主角、世界观、金手指等信息",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "要读取的文件路径，比如 'my_novel_setting.txt'"
                    }
                },
                "required": ["file_path"]
            }
        }
    }
]

# 3. 准备对话历史
messages = [
    {"role": "user", "content": "帮我查一下我的文件'E:\\novel_setting.txt'里的小说的主角叫什么名字？他有什么金手指？"}
]

print("📡 第一次请求大模型...")
# 4. 第一次调用：带上网关说明书
response = client.chat.completions.create(
    model="qwen-plus",
    messages=messages,
    tools=tools,
    temperature=0.1
)

# 拿到大模型的回复
message = response.choices[0].message
messages.append(message) # 把大模型的思考加入历史

# 5. 检查大模型是不是决定调用工具
if message.tool_calls:
    print("🤖 大模型决定调用工具！")
    
    # 遍历大模型可能发起的多个工具调用（这里通常只有一个）
    for tool_call in message.tool_calls:
        function_name = tool_call.function.name
        arguments = json.loads(tool_call.function.arguments)
        
        print(f"🔧 提取到工具名: {function_name}, 参数: {arguments}")
        
        # 6. 执行本地函数（手脚开始干活）
        if function_name == "read_novel_setting":
            file_path = arguments.get("file_path")
            result = read_novel_setting(file_path)
            print(f"📄 本地读取结果: {result[:20]}...") # 打印前20个字看看
            
            # 7. 把结果塞回给大模型
            messages.append({
                "role": "tool",
                "content": result,
                "tool_call_id": tool_call.id
            })

    print("\n📡 第二次请求大模型（让它根据设定生成回答）...")
    # 8. 第二次调用：让大模型根据读出来的数据回答用户
    second_response = client.chat.completions.create(
        model="qwen-plus",
        messages=messages
    )
    
    print("\n=== 💡 AI 的最终回答 ===")
    print(second_response.choices[0].message.content)

else:
    print("大模型没有调用工具，直接回答了：")
    print(message.content)