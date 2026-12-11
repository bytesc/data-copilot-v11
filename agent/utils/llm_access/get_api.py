# 从文件中读取API密钥。调用方传入完整路径；密钥文件位于
# agent/utils/llm_access/ 下，默认文件名为 api_key_openai.txt
# （见 agent/utils/llm_access/LLM.py）。
def get_api_key_from_file(file_path):
    with open(file_path, 'r') as file:
        api_key = file.read().strip()
    return api_key

