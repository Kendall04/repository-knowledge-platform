"""AWS Lambda entry point.

The same FastAPI application the local server runs, behind a Lambda function
URL. Everything is configured through the environment (see ``Settings``):
a DynamoDB table for limits and the answer cache, a Parameter Store name for
the model API key, and the path prefix the function is reached under.
"""

from mangum import Mangum

from .api import create_app
from .service import Runtime, Settings

runtime = Runtime(Settings.from_env())
handler = Mangum(create_app(runtime), lifespan="off")
