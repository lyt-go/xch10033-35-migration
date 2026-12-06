.PHONY: install backend frontend e2e

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

# 无 Docker 环境下的卷迁移端到端验收（目录模拟卷、uvicorn 进程模拟容器）
e2e:
	python3 -I ops/test_e2e.py
