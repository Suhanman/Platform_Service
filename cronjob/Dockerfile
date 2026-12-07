# 댓글 트래픽 CronJob 이미지 (prjoect_Develop/first_step_plan.md 6장)
#   docker build -t suhannugul/mentor:cronjob_v1 .
#
# 미니 PC LLM 에 댓글 50개 생성 요청 → 플랫폼 서버 predict 순차 전송 → 3-5 라벨 규칙 → 종료 메시지 요약
# 이미지에는 토큰·주소를 넣지 않는다 (토큰은 Secret mentor-llm, 주소는 CronJob 명세 환경변수)
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /job
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./

# 다른 Job 이미지와 같은 uid 1000 (볼륨은 1단계에 없음 — 2단계 mentor-csv 읽기 전용 마운트 대비)
RUN groupadd --gid 1000 job && useradd --uid 1000 --gid 1000 --no-create-home job
USER 1000:1000

CMD ["python", "main.py"]
