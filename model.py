import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

_ = load_dotenv()

api_key = os.getenv('DASHSCOPE_API_KEY')
if not api_key:
    raise RuntimeError(
        '未检测到 DASHSCOPE_API_KEY，请在 .env 文件或环境变量中配置后再运行。'
    )

base_url = os.getenv('DASHSCOPE_API_BASE_URL')
if not base_url:
    raise RuntimeError(
        '未检测到 DASHSCOPE_API_BASE_URL，请在 .env 文件或环境变量中配置后再运行。'
    )

model = ChatOpenAI(
    model='qwen-plus',
    temperature=0.7,
    api_key=SecretStr(api_key),
    base_url=base_url,
)

# response = model.invoke([
#     {"role": "user", "content": "你好"},
# ])
# print(response)
