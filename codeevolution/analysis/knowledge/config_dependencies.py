"""Classify configuration keys, imports, and build manifests as external dependencies.

An external dependency is anything the service does not own: a database, a cache,
a message broker, an object store, a payment gateway, a client SDK.  The graph
only sees the ``import`` lines a compiler kept; a Spring Boot service declares
most of that surface in ``application.yml``/``application.properties`` (a
datasource URL, a Redis host, an OSS endpoint) and in ``pom.xml`` (the driver and
starter artifacts).  Reading just one of those three sources is why the inventory
used to list a module the deployment cannot reach, or miss a database entirely.

The three rule tables below are the single classification point so a key, an
import, and a Maven coordinate for the same middleware land on the same
``(category, label)`` pair and therefore aggregate into one row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .config_files import ConfigEntry, ManifestDependency, redact_value


def _has_token(text: str, token: str) -> bool:
    """Boundary-aware token match, so ``jwt`` does not hit ``jsonwebtoken``."""
    return re.search(
        rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text, re.IGNORECASE
    ) is not None


# --------------------------------------------------------------------------
# code references (imports, decorators, fully-qualified names)
# --------------------------------------------------------------------------

_CODE_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("database", "MySQL", ("mysql", "mariadb")),
    ("database", "PostgreSQL", ("postgresql", "postgres", "psycopg")),
    ("database", "Oracle", ("ojdbc", "oracle.jdbc")),
    ("database", "SQL Server", ("sqlserver", "mssql")),
    ("database", "MongoDB", ("mongodb", "mongo", "pymongo")),
    ("database", "SQLite", ("sqlite", "sqlite3")),
    ("database", "SQLAlchemy", ("sqlalchemy",)),
    ("database", "MyBatis", ("mybatis", "ibatis")),
    ("database", "Hibernate / JPA", ("hibernate", "jakarta.persistence", "javax.persistence")),
    ("database", "HikariCP", ("hikari",)),
    ("database", "Druid pool", ("druid",)),
    ("cache", "Redis", ("redis", "jedis", "lettuce", "redisson")),
    ("cache", "Memcached", ("memcached", "pymemcache")),
    ("cache", "Caffeine", ("caffeine", "guava.cache")),
    ("message-queue", "Kafka", ("kafka",)),
    ("message-queue", "RabbitMQ", ("rabbitmq", "spring-rabbit", "amqp")),
    ("message-queue", "RocketMQ", ("rocketmq",)),
    ("message-queue", "ActiveMQ", ("activemq",)),
    ("message-queue", "Celery", ("celery",)),
    ("search", "Elasticsearch", ("elasticsearch", "elastic", "elastic.co")),
    ("search", "Solr", ("solr",)),
    ("object-storage", "MinIO", ("minio",)),
    ("object-storage", "Aliyun OSS", ("aliyun.oss", "aliyun-sdk-oss", "oss")),
    ("object-storage", "AWS S3", ("aws.s3", "amazonaws.s3", "boto3", "s3client")),
    ("cloud", "AWS SDK", ("boto3", "amazonaws", "aws-sdk")),
    ("cloud", "Google Cloud SDK", ("google-cloud", "google.cloud")),
    ("cloud", "Alibaba Cloud SDK", ("aliyun", "alibabacloud")),
    ("registry", "Nacos", ("nacos",)),
    ("registry", "Eureka", ("eureka", "spring-cloud-netflix")),
    ("registry", "Consul", ("consul",)),
    ("registry", "ZooKeeper", ("zookeeper", "curator")),
    ("registry", "etcd", ("etcd",)),
    ("auth", "JWT", ("jsonwebtoken", "jjwt", "java-jwt", "jwt", "pyjwt")),
    ("auth", "OAuth / OIDC", ("oauth", "openid", "oidc", "keycloak")),
    ("auth", "Spring Security", ("springframework.security", "spring-security", "passport")),
    ("auth", "bcrypt", ("bcrypt",)),
    ("payment", "Alipay", ("alipay",)),
    ("payment", "WeChat Pay", ("wxpay", "wechatpay", "wechat.pay")),
    ("payment", "Stripe", ("stripe",)),
    ("http-client", "Feign", ("feign",)),
    ("http-client", "OpenFeign / LoadBalancer", ("loadbalancer",)),
    ("http-client", "OkHttp", ("okhttp",)),
    ("http-client", "Apache HttpClient", ("httpclient", "httpcomponents")),
    ("http-client", "RestTemplate / WebClient", ("resttemplate", "webclient")),
    ("http-client", "Python requests", ("requests",)),
    ("http-client", "Python httpx", ("httpx",)),
    ("http-client", "axios", ("axios",)),
    ("http-client", "JS fetch", ("node-fetch", "undici")),
    ("http-client", "gRPC", ("grpc",)),
    ("observability", "OpenTelemetry", ("opentelemetry", "otel")),
    ("observability", "Sentry", ("sentry",)),
    ("observability", "Zipkin / SkyWalking", ("zipkin", "skywalking")),
    ("observability", "Prometheus", ("prometheus", "micrometer")),
    ("observability", "Logging (Log4j/Logback)", ("log4j", "logback", "slf4j", "logstash")),
    ("scheduling", "XXL-JOB", ("xxl-job", "xxl.job")),
    ("scheduling", "Quartz", ("quartz",)),
    ("notification", "SMTP / Mail", ("mail", "smtp", "jakarta.mail")),
    ("notification", "SMS Gateway", ("sms", "aliyun-sms")),
    ("document", "Swagger / OpenAPI", ("springfox", "springdoc", "swagger", "openapi")),
    ("document", "OnlyOffice / document conversion", ("onlyoffice", "libreoffice", "poi")),
)

# Spring Boot starters that only describe the runtime, never an outbound peer.
_NON_DEPENDENCY_TOKENS = ("starter-parent", "spring-boot-devtools", "lombok")


def classify_code_reference(reference: str) -> tuple[str | None, str | None]:
    """Classify an import / decorator / qualified name."""
    lowered = (reference or "").lower()
    if not lowered:
        return None, None
    for category, label, tokens in _CODE_RULES:
        if any(_has_token(lowered, token) for token in tokens):
            return category, label
    return None, None


# --------------------------------------------------------------------------
# build manifests
# --------------------------------------------------------------------------

_MANIFEST_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("database", "MySQL", ("mysql", "mariadb")),
    ("database", "PostgreSQL", ("postgresql", "postgres")),
    ("database", "Oracle", ("ojdbc", "oracle")),
    ("database", "SQL Server", ("sqlserver", "mssql")),
    ("database", "MongoDB", ("mongodb", "mongo-java-driver")),
    ("database", "SQLite", ("sqlite",)),
    ("database", "MyBatis", ("mybatis",)),
    ("database", "Hibernate / JPA", ("hibernate", "spring-boot-starter-data-jpa")),
    ("database", "HikariCP", ("hikari",)),
    ("database", "Druid pool", ("druid",)),
    ("database", "Connection pool", ("commons-dbcp", "tomcat-jdbc")),
    ("cache", "Redis", ("redis", "jedis", "lettuce", "redisson", "spring-boot-starter-data-redis")),
    ("cache", "Memcached", ("memcached", "spymemcached")),
    ("cache", "Caffeine", ("caffeine",)),
    ("message-queue", "Kafka", ("kafka",)),
    ("message-queue", "RabbitMQ", ("rabbitmq", "amqp")),
    ("message-queue", "RocketMQ", ("rocketmq",)),
    ("message-queue", "ActiveMQ", ("activemq",)),
    ("search", "Elasticsearch", ("elasticsearch",)),
    ("object-storage", "MinIO", ("minio",)),
    ("object-storage", "Aliyun OSS", ("aliyun-sdk-oss", "aliyun.oss", "oss")),
    ("object-storage", "AWS S3", ("aws-java-sdk-s3", "awssdk.s3")),
    ("registry", "Nacos", ("nacos",)),
    ("registry", "Eureka", ("eureka", "spring-cloud-starter-netflix-eureka")),
    ("registry", "Consul", ("consul",)),
    ("registry", "ZooKeeper", ("zookeeper", "curator")),
    ("auth", "JWT", ("jjwt", "java-jwt", "jsonwebtoken", "nimbus-jose-jwt")),
    ("auth", "OAuth / OIDC", ("oauth", "keycloak", "spring-boot-starter-oauth2")),
    ("auth", "Spring Security", ("spring-boot-starter-security", "spring-security")),
    ("auth", "Shiro", ("shiro",)),
    ("payment", "Alipay", ("alipay",)),
    ("payment", "WeChat Pay", ("wxpay", "wechatpay")),
    ("http-client", "Feign", ("feign",)),
    ("http-client", "OkHttp", ("okhttp",)),
    ("http-client", "Apache HttpClient", ("httpclient", "httpcomponents")),
    ("http-client", "gRPC", ("grpc",)),
    ("observability", "OpenTelemetry", ("opentelemetry",)),
    ("observability", "Sentry", ("sentry",)),
    ("observability", "Prometheus", ("prometheus", "micrometer")),
    ("scheduling", "XXL-JOB", ("xxl-job",)),
    ("scheduling", "Quartz", ("quartz",)),
    ("notification", "SMTP / Mail", ("mail", "spring-boot-starter-mail")),
    ("document", "Swagger / OpenAPI", ("springfox", "springdoc", "swagger")),
    ("web", "Spring Boot Web", ("spring-boot-starter-web", "spring-boot-starter-webflux")),
    ("web", "Spring Cloud Gateway", ("spring-cloud-starter-gateway",)),
    ("web", "Nginx / reverse proxy", ("nginx",)),
)


def classify_manifest(dependency: ManifestDependency) -> tuple[str | None, str | None]:
    lowered = f"{dependency.name} {dependency.scope}".lower()
    if any(token in lowered for token in _NON_DEPENDENCY_TOKENS):
        return None, None
    for category, label, tokens in _MANIFEST_RULES:
        if any(_has_token(lowered, token) for token in tokens):
            return category, label
    return None, None


# --------------------------------------------------------------------------
# configuration files
# --------------------------------------------------------------------------

_IDENTIFIER = re.compile(r"[a-z_]")


def _key(key: str) -> str:
    return (key or "").lower()


def _value(value: str) -> str:
    return (value or "").strip()


_DB_SCHEMES: tuple[tuple[str, str], ...] = (
    ("jdbc:mysql", "MySQL"),
    ("jdbc:mariadb", "MySQL"),
    ("jdbc:postgresql", "PostgreSQL"),
    ("jdbc:oracle", "Oracle"),
    ("jdbc:sqlserver", "SQL Server"),
    ("jdbc:dm", "DM (Dameng)"),
    ("jdbc:clickhouse", "ClickHouse"),
    ("jdbc:h2", "H2"),
    ("jdbc:sqlite", "SQLite"),
    ("jdbc:phoenix", "Phoenix"),
)


def _database_from_value(value: str) -> tuple[str, str] | None:
    lowered = value.lower()
    for scheme, label in _DB_SCHEMES:
        if lowered.startswith(scheme):
            return "database", label
    if lowered.startswith(("mysql://", "postgresql://", "postgres://")):
        return "database", "PostgreSQL" if lowered.startswith("postgres") else "MySQL"
    if lowered.startswith("mongodb://") or lowered.startswith("mongodb+srv://"):
        return "database", "MongoDB"
    if lowered.startswith("jdbc:"):
        return "database", "JDBC"
    return None


# Ordered: the first match wins, so put the specific rules before generic ones.
_CONFIG_RULES: tuple[
    tuple[str, str, tuple[str, ...], tuple[str, ...]], ...
] = (
    # value-driven: a JDBC URL or a client scheme names the peer regardless of key
    (
        "database",
        "MySQL",
        (),
        ("jdbc:mysql", "jdbc:mariadb", "mysql://"),
    ),
    ("database", "PostgreSQL", (), ("jdbc:postgresql", "postgresql://", "postgres://")),
    ("database", "Oracle", (), ("jdbc:oracle",)),
    ("database", "SQL Server", (), ("jdbc:sqlserver",)),
    ("database", "DM (Dameng)", (), ("jdbc:dm",)),
    ("database", "MongoDB", (), ("mongodb://", "mongodb+srv://")),
    ("database", "JDBC", (), ("jdbc:",)),
    ("cache", "Redis", (), ("redis://", "rediss://")),
    ("message-queue", "Kafka", (), ("kafka://",)),
    ("message-queue", "RabbitMQ", (), ("amqp://", "amqps://")),
    ("registry", "ZooKeeper", (), ("zookeeper://",)),
    # key-driven: Spring Boot / middleware namespaces
    (
        "database",
        "MySQL",
        ("datasource", "mysql", "jdbc"),
        ("com.mysql", "mysql", "jdbc:mysql"),
    ),
    ("database", "PostgreSQL", ("datasource", "postgres"), ("postgres", "org.postgresql")),
    ("database", "Oracle", ("datasource.oracle", "oracle"), ("oracle",)),
    ("database", "SQL Server", ("datasource.sqlserver", "sqlserver"), ("sqlserver",)),
    ("database", "MongoDB", ("mongodb", "mongo"), ("mongodb", "mongo")),
    ("database", "MyBatis", ("mybatis",), ()),
    ("cache", "Redis", ("redis",), ()),
    ("cache", "Memcached", ("memcached",), ()),
    ("message-queue", "Kafka", ("kafka",), ()),
    ("message-queue", "RabbitMQ", ("rabbitmq", "amqp"), ()),
    ("message-queue", "RocketMQ", ("rocketmq",), ()),
    ("message-queue", "ActiveMQ", ("activemq",), ()),
    ("search", "Elasticsearch", ("elasticsearch", "elastic"), ()),
    ("object-storage", "MinIO", ("minio",), ()),
    ("object-storage", "Aliyun OSS", ("aliyun.oss", "oss."), ()),
    ("object-storage", "AWS S3", ("aws.s3", "s3."), ()),
    ("registry", "Nacos", ("nacos",), ()),
    ("registry", "Eureka", ("eureka",), ()),
    ("registry", "Consul", ("consul",), ()),
    ("registry", "ZooKeeper", ("zookeeper",), ()),
    ("auth", "JWT", ("jwt",), ()),
    ("auth", "OAuth / OIDC", ("oauth", "oidc", "keycloak"), ()),
    ("payment", "Alipay", ("alipay",), ()),
    ("payment", "WeChat Pay", ("wxpay", "wechatpay", "wechat.pay"), ()),
    ("payment", "Stripe", ("stripe",), ()),
    ("http-client", "Feign", ("feign",), ()),
    ("observability", "OpenTelemetry", ("otel", "opentelemetry"), ()),
    ("observability", "Zipkin / SkyWalking", ("zipkin", "skywalking"), ()),
    ("observability", "Prometheus", ("prometheus", "micrometer"), ()),
    ("scheduling", "XXL-JOB", ("xxl.job", "xxl-job"), ()),
    ("scheduling", "Quartz", ("quartz",), ()),
    ("notification", "SMTP / Mail", ("spring.mail", "mail.host", "smtp"), ()),
    ("document", "OnlyOffice / document conversion", ("onlyoffice",), ()),
)

# Keys that merely *mention* a middleware without configuring a peer
# (``spring.redis.enabled: false``, ``mybatis.mapper-locations``).
_NON_TARGET_KEYS = (
    "enabled",
    "enabled-",
    "mapper-locations",
    "type-aliases-package",
    "config-location",
    "properties",
    "class",
    "logo",
    "banner",
    "description",
    "version",
    "url-pattern",
)


def classify_config_entry(entry: ConfigEntry) -> tuple[str | None, str | None]:
    """Classify one declared configuration key/value pair.

    A rule matches when every dimension it declares matches:
    key-only rules read the namespace, value-only rules read the URL/scheme,
    and rules declaring both require both (so ``spring.redis.host`` cannot be
    classified by an unrelated ``redis`` mention in some other value).
    """
    key = _key(entry.key)
    value = _value(entry.value).lower()

    from_value = _database_from_value(value) if value else None
    if from_value:
        return from_value

    for category, label, key_tokens, value_tokens in _CONFIG_RULES:
        if not key_tokens and not value_tokens:
            continue
        if key_tokens and not any(token in key for token in key_tokens):
            continue
        if value_tokens and not any(token in value for token in value_tokens):
            continue
        if key_tokens and any(token in key for token in _NON_TARGET_KEYS):
            # ``spring.redis.enabled`` is a switch, not a peer declaration.
            continue
        return category, label
    return None, None


def config_key_is_secret(key: str) -> bool:
    lowered = _key(key)
    return any(
        token in lowered
        for token in (
            "password",
            "passwd",
            "pwd",
            "secret",
            "token",
            "accesskey",
            "access-key",
            "privatekey",
            "private-key",
            "apikey",
            "api-key",
            "appkey",
            "app-key",
            "appsecret",
            "app-secret",
            "clientsecret",
            "client-secret",
        )
    )


def evidence_value(entry: ConfigEntry) -> str:
    """Redacted value for the report: secrets masked, URL credentials dropped."""
    return redact_value(entry.key, _value(entry.value))


def iter_matches(entries: Iterable[ConfigEntry]) -> Iterable[tuple[ConfigEntry, str, str]]:
    for entry in entries:
        category, label = classify_config_entry(entry)
        if category and label:
            yield entry, category, label
