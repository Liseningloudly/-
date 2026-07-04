# -
开源的代码
meta mcp 现在这个服务端主要具备这几类功能（已在 meta_mcp_server.py 中实现）：
meta_ping  
基础健康检查。返回 Python 版本、当前配置的 meta_post64.bat 路径、服务器版本等基本信息。  
实现位置：[meta_mcp_server.py]

meta_status  
校验 META 可执行文件是否可用（是否存在、是否可执行）。  
尝试探测版本（可命中超时），返回可用性和版本线索。  
实现位置：[meta_mcp_server.py]

meta_batch_run
接收一段 META batch 脚本文本，写入会话文件后调用 meta_post64.bat -batch <session> 执行。  
返回执行结果（stdout/stderr、返回码、超时信息等）。  
实现位置：[meta_mcp_server.py]

meta_batch_run_file
直接执行已有 .ses 会话文件。  
返回同样的执行结果结构。  
实现位置：[meta_mcp_server.py]

安装教程
环境准备（Windows）安装 Python 3.10+（项目里用的是 3.12）。
先进入项目目录：cd "E:\"


创建/启用虚拟环境（推荐）
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
安装 MCP 运行时
pip install mcp
安装项目依赖
pip install -r requirements.txt
