"""Controlled, allowlisted in-memory tool registry for Phase 2."""

import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic_ai.toolsets import FunctionToolset

from forgezero.inference.errors import ToolExecutionError


class MultiplyArgs(BaseModel):
    """Validated arguments for the harmless in-memory multiply tool."""

    a: int
    b: int


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """Metadata and implementation for an allowlisted in-memory tool."""

    name: str
    description: str
    arg_model: type[BaseModel]
    func: Callable[..., Any]


def _multiply_impl(a: int, b: int) -> int:
    return a * b


class ToolRegistry:
    """Explicit allowlist registry for harmless, bounded in-memory tools."""

    def __init__(self, *, max_calls_per_run: int = 4) -> None:
        if max_calls_per_run < 0:
            raise ValueError("max_calls_per_run must be non-negative.")
        self.max_calls_per_run = max_calls_per_run
        self._tools: dict[str, RegisteredTool] = {}
        self.calls_executed: int = 0
        self.call_log: list[tuple[str, dict[str, Any], str]] = []

    def register(
        self,
        *,
        name: str,
        description: str,
        arg_model: type[BaseModel],
        func: Callable[..., Any],
    ) -> None:
        """Register an explicitly allowlisted tool."""
        if not name or not name.isidentifier():
            raise ValueError(f"Invalid tool name '{name}'.")
        self._tools[name] = RegisteredTool(
            name=name,
            description=description,
            arg_model=arg_model,
            func=func,
        )

    @classmethod
    def with_demo_multiply(cls, *, max_calls_per_run: int = 4) -> "ToolRegistry":
        """Create a registry containing only the harmless in-memory multiply tool."""
        registry = cls(max_calls_per_run=max_calls_per_run)
        registry.register(
            name="multiply",
            description="Multiply two integers and return the exact product.",
            arg_model=MultiplyArgs,
            func=_multiply_impl,
        )
        return registry

    @property
    def tool_names(self) -> frozenset[str]:
        """Return the set of allowlisted tool names in this registry."""
        return frozenset(self._tools)

    def reset_run_counts(self) -> None:
        """Reset per-request tool invocation counters."""
        self.calls_executed = 0
        self.call_log.clear()

    def invoke(self, name: str, raw_args: dict[str, Any]) -> str:
        """Validate, bound, execute, and serialize a registered tool call."""
        if name not in self._tools:
            raise ToolExecutionError(f"Tool '{name}' is not allowlisted.")

        if self.calls_executed >= self.max_calls_per_run:
            raise ToolExecutionError(
                f"Tool call limit exceeded ({self.calls_executed} >= {self.max_calls_per_run})."
            )

        tool = self._tools[name]
        try:
            validated = tool.arg_model.model_validate(raw_args)
        except ValidationError as exc:
            raise ToolExecutionError(f"Invalid arguments for tool '{name}': {exc}") from exc

        self.calls_executed += 1
        try:
            result = tool.func(**validated.model_dump())
        except Exception as exc:  # noqa: BLE001
            raise ToolExecutionError(f"Tool '{name}' failed: {exc}") from exc

        serialized = json.dumps({"result": result})
        self.call_log.append((name, validated.model_dump(), serialized))
        return serialized

    def build_pydantic_toolset(self) -> FunctionToolset[None]:
        """Build a Pydantic AI FunctionToolset enforcing this registry's allowlist and limits."""
        toolset: FunctionToolset[None] = FunctionToolset()
        for tool in self._tools.values():
            if tool.name == "multiply":

                def multiply(a: int, b: int) -> str:
                    """Multiply two integers and return the exact JSON-serialized product."""
                    return self.invoke("multiply", {"a": a, "b": b})

                toolset.add_function(multiply, name="multiply", description=tool.description)
            else:
                params: list[inspect.Parameter] = []
                annotations: dict[str, Any] = {"return": str}
                for fname, finfo in tool.arg_model.model_fields.items():
                    ann = finfo.annotation if finfo.annotation is not None else Any
                    annotations[fname] = ann
                    default = inspect.Parameter.empty if finfo.is_required() else finfo.default
                    params.append(
                        inspect.Parameter(
                            fname,
                            inspect.Parameter.KEYWORD_ONLY,
                            default=default,
                            annotation=ann,
                        )
                    )

                def _make_wrapper(
                    bound_name: str,
                    bound_doc: str,
                    bound_ann: dict[str, Any],
                    bound_params: list[inspect.Parameter],
                ) -> Callable[..., str]:
                    def _wrapped(**kwargs: Any) -> str:
                        return self.invoke(bound_name, kwargs)

                    _wrapped.__name__ = bound_name
                    _wrapped.__doc__ = bound_doc
                    _wrapped.__annotations__ = bound_ann
                    _wrapped.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
                        bound_params, return_annotation=str
                    )
                    return _wrapped

                toolset.add_function(
                    _make_wrapper(tool.name, tool.description, annotations, params),
                    name=tool.name,
                    description=tool.description,
                )
        return toolset
