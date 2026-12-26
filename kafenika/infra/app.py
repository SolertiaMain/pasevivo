#!/usr/bin/env python3
import os

import aws_cdk as cdk

from coffee_rewards_stack import CoffeeRewardsStack

app = cdk.App()
CoffeeRewardsStack(
    app,
    "KafenikaRewardsStack",
    env=cdk.Environment(
        account=os.getenv("CDK_DEFAULT_ACCOUNT"),
        region=os.getenv("CDK_DEFAULT_REGION", "us-east-1"),
    ),
)
app.synth()
