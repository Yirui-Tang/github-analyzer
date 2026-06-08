# Render 长期部署：需先在 https://dashboard.render.com 注册并安装 Render CLI
# 安装：npm install -g render-cli  或  scoop install render
#
# 用法：
#   1. 将本项目推送到 GitHub 仓库
#   2. render login
#   3. 在 Render 控制台 New > Blueprint，连接 GitHub 仓库（自动读取 render.yaml）
#   4. 在 Environment 中填入 AI_API_KEY、GITHUB_TOKEN（勿提交到 Git）
#
# 或使用 Docker 在云服务器长期运行：
#   docker compose up -d --build

Write-Host "GitMentor 长期部署说明" -ForegroundColor Cyan
Write-Host ""
Write-Host "方式 A - Render（推荐，免费档）"
Write-Host "  1. git init && git add . && git commit -m 'deploy'"
Write-Host "  2. 推送到 GitHub 新仓库"
Write-Host "  3. https://dashboard.render.com -> New -> Blueprint -> 选仓库"
Write-Host "  4. 设置环境变量 AI_API_KEY、GITHUB_TOKEN 后 Deploy"
Write-Host ""
Write-Host "方式 B - 自有服务器 Docker"
Write-Host "  docker compose up -d --build"
Write-Host "  访问 http://服务器IP:8000"
Write-Host ""
