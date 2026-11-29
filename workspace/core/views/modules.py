from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.mixins import CacheControlMixin
from workspace.core.module_registry import registry
from workspace.core.serializers import (
    CommandSerializer,
    CommandsQuerySerializer,
    ModuleSerializer,
)
from workspace.core.services.module_visibility import user_can_see_module
from workspace.core.services.search import list_commands


class ModulesView(CacheControlMixin, APIView):
    cache_max_age = 3600

    @extend_schema(
        tags=["Modules"],
        summary="List the modules the caller may see",
        responses=ModuleSerializer(many=True),
    )
    def get(self, request):
        modules = [
            module
            for module in registry.get_all()
            if user_can_see_module(request.user, module)
        ]
        return Response(ModuleSerializer(modules, many=True).data)


class CommandListView(CacheControlMixin, APIView):
    @extend_schema(
        tags=["Modules"],
        summary="List the commands of the palette",
        description=(
            "The pages to open and the actions to start that the modules the "
            "caller may see register, in palette order."
        ),
        parameters=[CommandsQuerySerializer],
        responses=CommandSerializer(many=True),
    )
    def get(self, request):
        asked = CommandsQuerySerializer(data=request.query_params)
        asked.is_valid(raise_exception=True)
        commands = list_commands(request.user, asked.validated_data.get("q", ""))
        return Response(CommandSerializer(commands, many=True).data)
