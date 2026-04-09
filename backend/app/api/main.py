from fastapi import APIRouter

from app.api.routes import (
    items,
    login,
    published,
    users,
    utils,
    videos,
    survey,
    sessions,
    export,
    support,
    feedback,
    fetch,
    upload,
    progress,
    project,
    teams,
    comments,
    audios,
    products,
    folders,
    oauth,
    cloud_download,
    youtube,
    stripe,
    auto_clipping,
)

api_router = APIRouter()
api_router.include_router(login.router, tags=["login"])
api_router.include_router(users.router, prefix="/users", tags=["users"])
api_router.include_router(utils.router, prefix="/utils", tags=["utils"])
api_router.include_router(items.router, prefix="/items", tags=["items"])
api_router.include_router(videos.router, prefix="/videos", tags=["videos"])
api_router.include_router(audios.router, prefix="/audios", tags=["audios"])
api_router.include_router(folders.router, prefix="/folders", tags=["folders"])
api_router.include_router(survey.router, prefix="/survey", tags=["survey"])
api_router.include_router(sessions.router, prefix="/sessions", tags=["sessions"])
api_router.include_router(export.router, prefix="/export", tags=["export"])
api_router.include_router(support.router, prefix="/support", tags=["support"])
api_router.include_router(feedback.router, prefix="/feedback", tags=["feedback"])
api_router.include_router(project.router, prefix="/projects", tags=["project"])
api_router.include_router(fetch.router, tags=["fetch"])
api_router.include_router(upload.router, tags=["upload"])
api_router.include_router(progress.router, tags=["progress"])
api_router.include_router(teams.router, prefix="/teams", tags=["teams"])
api_router.include_router(comments.router, prefix="/comments", tags=["comments"])
api_router.include_router(published.router, prefix="/published", tags=["published"])
api_router.include_router(products.router, prefix="/products", tags=["products"])
api_router.include_router(oauth.router, tags=["oauth"])
api_router.include_router(cloud_download.router, tags=["cloud-download"])
api_router.include_router(youtube.router, tags=["youtube"])
api_router.include_router(stripe.router, prefix="/stripe", tags=["stripe"])
api_router.include_router(auto_clipping.router, tags=["auto-clipping"])
