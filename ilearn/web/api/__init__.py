from flask import Blueprint

api_bp = Blueprint("api", __name__)

# 注册顺序即路由注册顺序；子模块各自 import api_bp 挂路由
from . import (  # noqa: E402,F401
    auth,
    cancel,
    convo,
    library,
    practice,
    stats,
    study,
    system,
    terms,
)

__all__ = ["api_bp"]
