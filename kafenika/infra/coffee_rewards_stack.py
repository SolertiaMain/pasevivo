from __future__ import annotations

import json
import os

from aws_cdk import (
    ArnFormat,
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigateway as apigateway,
    aws_certificatemanager as acm,
    aws_budgets as budgets,
    Tags,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_scheduler as scheduler,
    aws_secretsmanager as secretsmanager,
)
from constructs import Construct


class CoffeeRewardsStack(Stack):
    """AWS resources dedicated to Kafenika Coffee Rehab, with isolated business data and shared Google issuer."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        Tags.of(self).add("Project", "Kafenika")
        Tags.of(self).add("Platform", "PaseVivo")
        public_base = os.getenv("CAFE_PUBLIC_BASE_URL", "https://kafenikacoffee.com")
        certificate_arn = os.getenv("KAFENIKA_CERTIFICATE_ARN", "arn:aws:acm:us-east-1:345667997438:certificate/e6559f26-66a6-4eae-ae47-f92fea889e4c")
        apple_pass_type_id = os.getenv("APPLE_PASS_TYPE_ID", "pass.com.pasevivo.kafenika.loyalty")
        apple_team_id = os.getenv("APPLE_TEAM_ID", "LY46NBJ9S4")
        enrollment_enabled = os.getenv("ENROLLMENT_ENABLED", "true").lower() == "true"
        jobs_enabled = os.getenv("JOBS_ENABLED", str(enrollment_enabled)).lower() == "true"
        if enrollment_enabled and (not apple_pass_type_id or not certificate_arn or public_base != "https://kafenikacoffee.com"):
            raise ValueError("Production enrollment requires the dedicated Apple identity, issued ACM certificate and canonical public base")

        customers = dynamodb.Table(
            self, "CoffeeCustomers", table_name="KafenikaRewardsCustomers",
            partition_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            time_to_live_attribute="expires_at",
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True), removal_policy=RemovalPolicy.RETAIN,
        )
        customers.add_global_secondary_index(
            index_name="ByGenerationStatus",
            partition_key=dynamodb.Attribute(name="generation_status", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="created_at", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.KEYS_ONLY,
        )
        registrations = dynamodb.Table(
            self, "CoffeeWalletRegistrations", table_name="KafenikaRewardsWalletRegistrations",
            partition_key=dynamodb.Attribute(name="device_library_id", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="pass_key", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True), removal_policy=RemovalPolicy.RETAIN,
        )
        registrations.add_global_secondary_index(
            index_name="ByPass", partition_key=dynamodb.Attribute(name="pass_key", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="device_library_id", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )
        activity = dynamodb.Table(
            self, "CoffeeRewardActivity", table_name="KafenikaRewardsActivity",
            partition_key=dynamodb.Attribute(name="event_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True), removal_policy=RemovalPolicy.RETAIN,
        )
        activity.add_global_secondary_index(
            index_name="ByCustomer", partition_key=dynamodb.Attribute(name="customer_number", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="created_at", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )
        activity.add_global_secondary_index(
            index_name="ByJobStatus",
            partition_key=dynamodb.Attribute(name="status", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="next_retry_at", type=dynamodb.AttributeType.NUMBER),
            projection_type=dynamodb.ProjectionType.INCLUDE,
            non_key_attributes=["job_id", "record_type", "processing_started_at"],
        )
        promotions = dynamodb.Table(
            self, "CoffeePromotions", table_name="KafenikaRewardsPromotions",
            partition_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True), removal_policy=RemovalPolicy.RETAIN,
        )
        promotions.add_global_secondary_index(
            index_name="ByCampaignType",
            partition_key=dynamodb.Attribute(name="record_type", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="ends_epoch", type=dynamodb.AttributeType.NUMBER),
            projection_type=dynamodb.ProjectionType.ALL,
        )
        bucket = s3.Bucket(
            self, "CoffeeRewardPasses", block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED, enforce_ssl=True, versioned=True,
            removal_policy=RemovalPolicy.RETAIN,
            lifecycle_rules=[s3.LifecycleRule(noncurrent_version_expiration=Duration.days(30))],
        )

        # Import the dedicated signing credentials after Apple Developer issuance.
        apple_secret_name = os.getenv("APPLE_WALLET_SECRET_NAME", "pasevivo/kafenika/apple-wallet")
        wallet_secret = secretsmanager.Secret.from_secret_name_v2(
            self, "ExistingAppleWalletSecret", apple_secret_name)
        google_secret_name = os.getenv(
            "GOOGLE_WALLET_SECRET_NAME", "pilates-membership/google-wallet-service-account"
        )
        google_wallet_secret = secretsmanager.Secret.from_secret_name_v2(
            self, "ExistingGoogleWalletSecret", google_secret_name)
        staff_secret = secretsmanager.Secret(
            self, "CoffeeStaffSecret", secret_name="kafenika/staff",
            description="Private key used by café staff to add stamps and redeem rewards",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                secret_string_template="{}", generate_string_key="staff_api_key",
                password_length=40, exclude_punctuation=True),
        )

        function_logs = logs.LogGroup(
            self, "KafenikaApiLogs", log_group_name="/aws/lambda/KafenikaRewardsApi",
            retention=logs.RetentionDays.ONE_WEEK, removal_policy=RemovalPolicy.RETAIN,
        )
        function = lambda_.DockerImageFunction(
            self, "CoffeeRewardsApiFunction", function_name="KafenikaRewardsApi",
            code=lambda_.DockerImageCode.from_image_asset("."), architecture=lambda_.Architecture.X86_64,
            memory_size=1024, timeout=Duration.minutes(2), log_group=function_logs,
            environment={
                "CAFE_ENV": "production",
                "CUSTOMER_TABLE_NAME": customers.table_name,
                "REGISTRATION_TABLE_NAME": registrations.table_name,
                "ACTIVITY_TABLE_NAME": activity.table_name,
                "PROMOTION_TABLE_NAME": promotions.table_name,
                "BUCKET_NAME": bucket.bucket_name,
                # Use the stable name when reading; imported partial ARNs omit Secrets Manager's suffix.
                "WALLET_SECRET_ARN": apple_secret_name,
                "GOOGLE_WALLET_SECRET_ARN": google_secret_name,
                "GOOGLE_WALLET_ISSUER_ID": os.getenv(
                    "GOOGLE_WALLET_ISSUER_ID", "3388000000023156382"
                ),
                "GOOGLE_WALLET_CLASS_SUFFIX": os.getenv(
                    "GOOGLE_WALLET_CLASS_SUFFIX", "kafenika_coffee_rehab_v1"
                ),
                "STAFF_SECRET_ARN": staff_secret.secret_arn,
                "PUBLIC_BASE_URL": public_base,
                "APPLE_PASS_TYPE_ID": apple_pass_type_id,
                "APPLE_TEAM_ID": apple_team_id,
                "ENROLLMENT_ENABLED": str(enrollment_enabled).lower(),
                "CAFE_MINIMUM_PURCHASE_CENTS": os.getenv("CAFE_MINIMUM_PURCHASE_CENTS", "15000"),
                "BIRTHDAY_REWARDS_ENABLED": "true",
                "SCHEDULER_INDEXES_ENABLED": "true",
                "CAFE_ADDRESS": "C. Amberes 24, Juárez, Cuauhtémoc, 06600 Ciudad de México, CDMX, México",
                "CAFE_INSTAGRAM": "https://www.instagram.com/kafenika.mx/",
                "PRESIGNED_URL_TTL_SECONDS": "900",
                "CAFE_NAME": os.getenv("CAFE_NAME", "Kafenika Coffee Rehab"),
                "CAFE_CITY": os.getenv("CAFE_CITY", "Ciudad de México, CDMX"),
                "CAFE_CONTACT_EMAIL": os.getenv("CAFE_CONTACT_EMAIL", ""),
                "CAFE_TIMEZONE": os.getenv("CAFE_TIMEZONE", "America/Mexico_City"),
                "CAFE_CUSTOMER_START_NUMBER": os.getenv("CAFE_CUSTOMER_START_NUMBER", "001"),
                "CAFE_LATITUDE": os.getenv("CAFE_LATITUDE", ""),
                "CAFE_LONGITUDE": os.getenv("CAFE_LONGITUDE", ""),
            },
        )
        customers.grant_read_write_data(function); registrations.grant_read_write_data(function)
        activity.grant_read_write_data(function); bucket.grant_read_write(function)
        promotions.grant_read_write_data(function)
        wallet_secret.grant_read(function); google_wallet_secret.grant_read(function)
        staff_secret.grant_read(function)

        birthday_scheduler_role = iam.Role(
            self, "CoffeeBirthdaySchedulerRole",
            assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com"),
            description="Allows the daily birthday schedule to invoke the coffee rewards API",
        )
        function.grant_invoke(birthday_scheduler_role)
        scheduler.CfnSchedule(
            self, "CoffeeBirthdayRewardsSchedule",
            name="kafenika-daily-birthdays",
            description="Grants one annual birthday drink and refreshes Apple Wallet passes",
            flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
            schedule_expression="cron(0 8 * * ? *)",
            schedule_expression_timezone=os.getenv("CAFE_TIMEZONE", "America/Mexico_City"),
            state="ENABLED" if jobs_enabled else "DISABLED",
            target=scheduler.CfnSchedule.TargetProperty(
                arn=function.function_arn,
                role_arn=birthday_scheduler_role.role_arn,
                input=json.dumps({
                    "source": "coffee-rewards.birthday-schedule",
                    "detail-type": "Daily Birthday Rewards",
                }),
                retry_policy=scheduler.CfnSchedule.RetryPolicyProperty(
                    maximum_event_age_in_seconds=3600,
                    maximum_retry_attempts=2,
                ),
            ),
        )
        promotion_scheduler_role = iam.Role(
            self, "CoffeePromotionSchedulerRole",
            assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com"),
            description="Invokes due and expiring Wallet promotions every minute",
        )
        function.grant_invoke(promotion_scheduler_role)
        function.add_to_role_policy(iam.PolicyStatement(
            actions=["lambda:InvokeFunction"],
            resources=[self.format_arn(
                service="lambda", resource="function", resource_name="KafenikaRewardsApi",
                arn_format=ArnFormat.COLON_RESOURCE_NAME,
            )],
        ))
        scheduler.CfnSchedule(
            self, "CoffeePromotionsSchedule", name="kafenika-due-promotions",
            description="Sends scheduled Wallet campaigns and removes expired offers",
            flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
            schedule_expression="rate(1 minute)", state="ENABLED" if jobs_enabled else "DISABLED",
            target=scheduler.CfnSchedule.TargetProperty(
                arn=function.function_arn, role_arn=promotion_scheduler_role.role_arn,
                input=json.dumps({"source": "coffee-rewards.promotion-schedule"}),
                retry_policy=scheduler.CfnSchedule.RetryPolicyProperty(
                    maximum_event_age_in_seconds=300, maximum_retry_attempts=2,
                ),
            ),
        )

        api = apigateway.LambdaRestApi(
            self, "KafenikaRewardsPublicApi", rest_api_name="KafenikaRewardsPublicApi", handler=function,
            proxy=True, binary_media_types=["*/*"], cloud_watch_role=False,
            endpoint_types=[apigateway.EndpointType.REGIONAL],
            disable_execute_api_endpoint=bool(certificate_arn and public_base),
            deploy_options=apigateway.StageOptions(stage_name="prod", tracing_enabled=False,
                metrics_enabled=False, data_trace_enabled=False,
                throttling_rate_limit=5, throttling_burst_limit=10),
        )
        if certificate_arn:
            certificate = acm.Certificate.from_certificate_arn(self, "DomainCertificate", certificate_arn)
            for label, domain_name in (("Canonical", "kafenikacoffee.com"), ("Www", "www.kafenikacoffee.com")):
                domain = apigateway.DomainName(self, f"{label}Domain", domain_name=domain_name,
                    certificate=certificate, endpoint_type=apigateway.EndpointType.REGIONAL,
                    security_policy=apigateway.SecurityPolicy.TLS_1_2)
                domain.add_base_path_mapping(api, stage=api.deployment_stage)
                CfnOutput(self, f"{label}DnsTarget", value=domain.domain_name_alias_domain_name)
        budget_email = os.getenv("KAFENIKA_BUDGET_EMAIL", "")
        if budget_email:
            budgets.CfnBudget(self, "KafenikaBudget", budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name="Kafenika-monthly", budget_limit=budgets.CfnBudget.SpendProperty(amount=5, unit="USD"),
                budget_type="COST", time_unit="MONTHLY",
                cost_filters={"TagKeyValue": ["user:Project$Kafenika"]}),
                notifications_with_subscribers=[budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(comparison_operator="GREATER_THAN", notification_type="ACTUAL", threshold=80),
                    subscribers=[budgets.CfnBudget.SubscriberProperty(subscription_type="EMAIL", address=budget_email)])])
        CfnOutput(self, "RegistrationUrl", value=public_base or api.url)
        CfnOutput(self, "AppleWalletSecretName", value=apple_secret_name)
        CfnOutput(self, "ReusedGoogleWalletSecretName", value=google_secret_name)
        CfnOutput(
            self,
            "GoogleWalletClassId",
            value=(
                f"{os.getenv('GOOGLE_WALLET_ISSUER_ID', '3388000000023156382')}."
                f"{os.getenv('GOOGLE_WALLET_CLASS_SUFFIX', 'kafenika_coffee_rehab_v1')}"
            ),
        )
        CfnOutput(self, "StaffSecretName", value=staff_secret.secret_name)
        CfnOutput(self, "PassBucketName", value=bucket.bucket_name)
        CfnOutput(self, "CustomersTableName", value=customers.table_name)
        CfnOutput(self, "ActivityTableName", value=activity.table_name)
        CfnOutput(self, "PromotionsTableName", value=promotions.table_name)
