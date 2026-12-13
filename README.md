# Nexora

Nexora 是用于项目交付的多智能体协作工作台。此仓库包含 Python 后端、React 前端和用于 ECS 演示的预构建页面。

本地启动及演示工作板筛选步骤见 [demo/README.md](demo/README.md)。

## 华为云 ECS 演示

在 Ubuntu 24.04 专用演示实例中执行 `sudo bash deploy/ecs-demo.sh`。脚本安装锁定的后端依赖，写入五条示例任务并启动单进程服务。服务默认监听实例的回环地址和 8765 端口。

执行 `sudo bash deploy/verify-ecs-demo.sh` 可以检查页面入口、待办数据和失败交接的关联。
