import uvicorn

from src.config.env import Config

if __name__ == "__main__":
    uvicorn.run(
        "src.app:get_app",
        factory=True,
        host=Config.HOST,
        port=Config.PORT,
        reload=Config.RELOAD,
        access_log=False,
        server_header=False,
    )
