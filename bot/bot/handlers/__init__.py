from aiogram import Router

from .error import router as error_router
from .message import router as message_router
from .self_chat import router as self_chat_router

router = Router(name="telegram-handlers")
router.include_router(self_chat_router)
router.include_router(message_router)
router.include_router(error_router)

__all__ = ["router"]
