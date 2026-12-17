import sys
from pathlib import Path

# cronjob/ 의 모듈(main, llm, ...)을 import 할 수 있도록 경로에 추가
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
