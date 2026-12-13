"""单进程 HTTP 入口，支持直接运行或由 Uvicorn 导入。"""

import logging

import uvicorn
from dotenv import load_dotenv

from src.api import ApiSettings, create_app

load_dotenv()
logging.basicConfig()
logging.getLogger("src.api").setLevel(logging.INFO)
settings = ApiSettings.from_env()
app = create_app(settings=settings)

if __name__ == "__main__":
    uvicorn.run(app, host=settings.host, port=settings.port, workers=1, access_log=False)
