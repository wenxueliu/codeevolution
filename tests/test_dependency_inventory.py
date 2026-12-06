"""API-level integration coverage for the external-dependency inventory.

The point of this test is the cross-layer contract: a Spring Boot repository
declares its middleware in ``application.yml``/``application.properties`` and
``pom.xml``, and the knowledge API must report those peers — redacted — with
file/line evidence, not just whatever the Java import list happened to mention.
"""

import json
import sqlite3
import subprocess

from codeevolution.api import _request_dependencies, get_knowledge_report
from codeevolution.application.knowledge_service import KnowledgeService
from codeevolution.infrastructure.codegraph_sqlite import SQLiteCodeGraphRepository
from codeevolution.infrastructure.source_filesystem import FileSystemSourceProvider
from codeevolution.infrastructure.workspace_input_scanner import WorkspaceInputScanner
from codeevolution.knowledge import KnowledgeExtractor

APPLICATION_YML = """spring:
  application:
    name: payment-service
  datasource:
    url: jdbc:mysql://db:3306/payments?useUnicode=true&password=prod-pass
    username: root
  redis:
    host: redis
    port: 6379
  kafka:
    bootstrap-servers: kafka:9092
  mail:
    host: smtp.example.com
minio:
  endpoint: http://minio:9000
  accessKey: minio-access-key
  secretKey: minio-secret-key
jwt:
  secret: super-secret
"""

APPLICATION_PROPERTIES = """spring.elasticsearch.uris=http://es:9200
spring.datasource.druid.max-active=20
"""

POM_XML = """<project>
  <dependencies>
    <dependency>
      <groupId>com.mysql</groupId>
      <artifactId>mysql-connector-j</artifactId>
      <version>8.0.33</version>
    </dependency>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-data-redis</artifactId>
    </dependency>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-test</artifactId>
      <scope>test</scope>
    </dependency>
  </dependencies>
</project>
"""

JAVA_SERVICE = """package com.example.pay;

import org.springframework.data.redis.core.RedisTemplate;
import org.springframework.kafka.core.KafkaTemplate;

public class PaymentService {
    private RedisTemplate<String, String> redis;
    private KafkaTemplate<String, String> kafka;
}
"""


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _codegraph(path, yaml_path):
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE nodes (
            id TEXT, kind TEXT, name TEXT, qualified_name TEXT, file_path TEXT,
            language TEXT, start_line INTEGER, end_line INTEGER, signature TEXT,
            visibility TEXT, is_exported INTEGER, is_async INTEGER,
            is_static INTEGER, decorators TEXT
        );
        CREATE TABLE edges (
            id TEXT, source TEXT, target TEXT, kind TEXT, metadata TEXT,
            line INTEGER, col INTEGER, provenance TEXT
        );
        CREATE TABLE files (
            path TEXT, content_hash TEXT, language TEXT, size INTEGER,
            modified_at TEXT, indexed_at TEXT, node_count INTEGER
        );
        """
    )
    connection.execute(
        "INSERT INTO files VALUES (?, '', 'yaml', 0, '', '', 0)", (yaml_path,)
    )
    connection.execute(
        "INSERT INTO nodes VALUES (?, 'import', ?, ?, ?, 'java', 3, 3, ?, '', 1, 0, 0, NULL)",
        (
            "import-1",
            "org.springframework.data.redis.core.RedisTemplate",
            "org.springframework.data.redis.core.RedisTemplate",
            "src/main/java/com/example/pay/PaymentService.java",
            "import org.springframework.data.redis.core.RedisTemplate;",
        ),
    )
    connection.execute(
        "INSERT INTO nodes VALUES (?, 'import', ?, ?, ?, 'java', 4, 4, ?, '', 1, 0, 0, NULL)",
        (
            "import-2",
            "org.springframework.kafka.core.KafkaTemplate",
            "org.springframework.kafka.core.KafkaTemplate",
            "src/main/java/com/example/pay/PaymentService.java",
            "import org.springframework.kafka.core.KafkaTemplate;",
        ),
    )
    connection.commit()
    connection.close()


def _spring_boot_repository(tmp_path):
    repository = tmp_path / "payment-service"
    _write(repository / "src/main/resources/application.yml", APPLICATION_YML)
    _write(repository / "src/main/resources/application-dev.properties", APPLICATION_PROPERTIES)
    _write(repository / "pom.xml", POM_XML)
    _write(repository / "src/main/java/com/example/pay/PaymentService.java", JAVA_SERVICE)
    graph = repository / ".codegraph" / "codegraph.db"
    graph.parent.mkdir(parents=True, exist_ok=True)
    _codegraph(graph, "src/main/resources/application.yml")
    return repository, graph


def _dependency_payload(repository, graph):
    graph_repository = SQLiteCodeGraphRepository(str(graph))
    try:
        extractor = KnowledgeExtractor(graph_repository, FileSystemSourceProvider(repository))
        report = extractor.extract_all(include_llm=False)
    finally:
        graph_repository.close()
    return report["external_dependencies"]


def _rows(payload):
    return {
        "{}:{}".format(category["category"], dependency["label"]): dependency
        for category in payload["by_category"]
        for dependency in category["dependencies"]
    }


def test_spring_boot_configuration_declares_external_dependencies(tmp_path):
    repository, graph = _spring_boot_repository(tmp_path)

    payload = _dependency_payload(repository, graph)
    rows = _rows(payload)

    mysql = rows["database:MySQL"]
    assert mysql["sources"]["config"] >= 1
    assert mysql["sources"]["manifest"] >= 1
    assert "spring.datasource.url" in mysql["config_keys"]
    config_evidence = [item for item in mysql["evidence"] if item["source"] == "config"]
    assert any(
        item["file"] == "src/main/resources/application.yml"
        and item["line"] == 5
        and "jdbc:mysql://db:3306/payments" in item["detail"]
        for item in config_evidence
    )
    assert any("mysql-connector-j" in item for item in mysql["artifacts"])

    redis = rows["cache:Redis"]
    assert redis["sources"]["config"] >= 1
    assert redis["sources"]["manifest"] >= 1
    assert "spring.redis.host" in redis["config_keys"]

    kafka = rows["message-queue:Kafka"]
    # Evidence comes from configuration *and* the Java import list.
    assert kafka["sources"]["config"] >= 1
    assert kafka["sources"]["code"] >= 1
    assert "spring.kafka.bootstrap-servers" in kafka["config_keys"]

    assert "spring.mail.host" in rows["notification:SMTP / Mail"]["config_keys"]
    assert "minio.endpoint" in rows["object-storage:MinIO"]["config_keys"]
    assert "spring.elasticsearch.uris" in rows["search:Elasticsearch"]["config_keys"]

    # A test-scoped starter is declared in the manifest but is not a runtime peer.
    assert "http-client:Spring Boot Test" not in rows


def test_configuration_values_are_redacted_before_publication(tmp_path):
    repository, graph = _spring_boot_repository(tmp_path)

    payload = _dependency_payload(repository, graph)
    serialized = json.dumps(payload, ensure_ascii=False)

    assert "prod-pass" not in serialized
    assert "minio-access-key" not in serialized
    assert "minio-secret-key" not in serialized
    assert "super-secret" not in serialized
    # The URL peer itself stays readable: operations needs the host/database.
    assert "jdbc:mysql://db:3306/payments" in serialized


def test_configuration_is_discovered_even_when_the_graph_never_indexed_it(tmp_path):
    """``application-dev.properties`` is absent from the CodeGraph ``files``
    table; the source provider's inventory must still surface it."""
    repository, graph = _spring_boot_repository(tmp_path)

    payload = _dependency_payload(repository, graph)
    rows = _rows(payload)

    elasticsearch = rows["search:Elasticsearch"]
    assert any(
        item["file"] == "src/main/resources/application-dev.properties"
        for item in elasticsearch["evidence"]
    )


def test_knowledge_api_serves_dependency_evidence(tmp_path):
    repository, graph = _spring_boot_repository(tmp_path)
    graph_repository = SQLiteCodeGraphRepository(str(graph))
    service = KnowledgeService(
        KnowledgeExtractor(graph_repository, FileSystemSourceProvider(repository)),
        graph_repository.close,
    )
    # Call the route handler directly: the injected-service compatibility path
    # is what the Web console uses, and a TestClient worker thread would move
    # the SQLite connection off its creating thread.
    token = _request_dependencies.set({"knowledge_service": service})
    try:
        section = get_knowledge_report(section="deps")["external_dependencies"]
    finally:
        _request_dependencies.reset(token)
        service.close()

    assert section["version"] == 2
    assert section["sources"]["config"] >= 1
    assert section["config_files"] >= 2
    assert section["manifest_files"] >= 1
    rows = _rows(section)
    assert "database:MySQL" in rows


def test_snapshot_freeze_includes_spring_properties(tmp_path):
    repository = tmp_path / "svc"
    repository.mkdir()
    _write(repository / "src/main/resources/application.properties", "spring.redis.host=r\n")
    _write(repository / "README.md", "# svc\n")
    subprocess.run(["git", "-C", str(repository), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True)

    observation = WorkspaceInputScanner(repository).scan()

    by_path = {entry.path: entry.categories for entry in observation.entries}
    assert by_path["src/main/resources/application.properties"] == ("declared",)
