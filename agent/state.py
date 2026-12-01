from typing import Annotated

from langchain_core.messages import BaseMessage
from typing_extensions import TypedDict

from langgraph.graph.message import add_messages  # pyright: ignore[reportMissingTypeStubs]


class State(TypedDict):
    

    messages: Annotated[list[BaseMessage], add_messages]
    route : str
