from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
import ffxivbot.consumers as consumers
from django.core.asgi import get_asgi_application
from django.urls import re_path

application = ProtocolTypeRouter({
    'http': get_asgi_application(),
    'websocket': AuthMiddlewareStack(
        URLRouter([
            # url(r'^ws_api', consumers.APIConsumer),
            # url(r'^ws_event', consumers.EventConsumer),
            re_path(r'^ws(?!_)', consumers.WSConsumer.as_asgi()),
        ])
    )
})
