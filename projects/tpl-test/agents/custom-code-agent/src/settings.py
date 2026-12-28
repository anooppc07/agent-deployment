"""What the platform gives the container, and the model client built from it."""
import logging
import os

from agent_framework.foundry import FoundryChatClient
from azure.identity import DefaultAzureCredential


def required(name: str, who: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set ({who}).")
    return value


def client_factory(credential=None):
    """Returns a function that builds a NEW chat client on each call. The host refuses a client it has already seen in another
    request, so agents built per request need their own. The model is "<connection>/<model>", so every call goes through the
    AI gateway. The credential may be shared."""
    endpoint = required("FOUNDRY_PROJECT_ENDPOINT", "Foundry sets it in the hosted container")
    model = required("AZURE_AI_MODEL_DEPLOYMENT_NAME", "the pipeline sets it from agent.yaml `model`")
    credential = credential or DefaultAzureCredential()
    logging.getLogger("agent").info("starting in %s (project %s)", os.getenv("PLATFORM_ENVIRONMENT", "local"),
                                    os.getenv("PLATFORM_PROJECT", "-"))
    return lambda name="": FoundryChatClient(project_endpoint=endpoint, model=model, credential=credential)


def model_options() -> dict:
    """Options sent with every model call. The gateway reaches models over Chat Completions, where the GPT-6 models refuse tools
    unless reasoning is off: set REASONING_EFFORT to "none" for them. Leave it unset for a model that does not accept the value."""
    options = {"store": False}                 # the host keeps the conversation, so the model service does not store it
    effort = os.getenv("REASONING_EFFORT", "").strip()
    if effort:
        options["reasoning"] = {"effort": effort}
    return options


def configure_logging():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "WARNING"))
