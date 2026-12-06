from codeevolution.analysis.knowledge.api_contract import ApiContractExtractor
from codeevolution.analysis.knowledge.authorization import AuthorizationExtractor
from codeevolution.analysis.knowledge.config_usage import ConfigUsageExtractor
from codeevolution.analysis.knowledge.core_entities import CoreEntityExtractor
from codeevolution.analysis.knowledge.dependencies import DependencyExtractor
from codeevolution.analysis.knowledge.heatmap import HeatmapExtractor
from codeevolution.analysis.knowledge.interface_contract import InterfaceContractExtractor
from codeevolution.analysis.knowledge.layer_rules import LayerRuleExtractor
from codeevolution.analysis.knowledge.module_topology import ModuleTopologyExtractor
from codeevolution.analysis.knowledge.report_builder import KnowledgeReportBuilder
from codeevolution.analysis.knowledge.semantic import SemanticExtractor
from codeevolution.knowledge import KnowledgeExtractor


class QueryStub:
    def route_nodes(self):
        return [{"name": "GET /api/users", "file_path": "routes.py", "start_line": 3}]

    def decorated_handlers(self):
        return [
            {
                "id": "handler-1",
                "name": "get_user_by_id",
                "qualified_name": "routes.py::get_user_by_id",
                "file_path": "routes.py",
                "start_line": 8,
                "signature": "(self, user_id: str) -> User",
                "decorators": '["@router.get(\\"/api/users/{user_id}\\")"]',
            }
        ]

    def handler_for_route(self, _file_path, _route_line):
        return {
            "id": "handler-1",
            "name": "get_user_by_id",
            "qualified_name": "routes.py::get_user_by_id",
            "file_path": "routes.py",
            "start_line": 8,
            "signature": 'CommonResult<User> (@RequestHeader("Authorization") String token, @PathVariable Long user_id, @RequestBody UserRequest request)',
            "decorators": None,
        }

    def api_call_chain(self, _node_id):
        return [{"id": "handler-1", "name": "get_user_by_id"}, {"id": "service", "name": "find_user"}]

    def api_call_chain_mermaid(self, _node_id):
        return "graph TD\n    N0[\"get_user_by_id\"]\n    N1[\"find_user\"]\n    N0 --> N1"

    def type_schema(self, type_name):
        return {"name": type_name, "fields": [{"name": "id", "signature": "Long id"}]}


class DomainQueryStub:
    def domain_type_nodes(self):
        return [
            {"id": "product", "kind": "class", "name": "Product", "qualified_name": "domain::Product", "file_path": "src/domain/Product.java", "decorators": '[@Entity]'},
            {"id": "service", "kind": "class", "name": "ProductService", "qualified_name": "service::ProductService", "file_path": "src/service/ProductService.java", "decorators": None},
        ]

    def domain_type_relationships(self):
        return [{"source": "service", "target": "product", "kind": "references"}]

    def domain_type_field_counts(self):
        return [{"id": "product", "field_count": 8}, {"id": "service", "field_count": 1}]


class TopologyQueryStub:
    def module_import_edges(self):
        return [
            {"f1": "src/users/api.py", "f2": "src/users/service.py"},
            {"f1": "src/orders/api.py", "f2": "src/orders/service.py"},
        ]

    def cross_file_call_edges(self):
        return [{"f1": "src/users/service.py", "f2": "src/orders/service.py"}]


def test_report_builder_runs_dimensions_in_declared_order():
    calls = []
    builder = KnowledgeReportBuilder(
        {
            "api_contract": ApiContractExtractor(lambda: calls.append("api") or {"count": 1}),
            "layers": ApiContractExtractor(lambda: calls.append("layers") or []),
        }
    )

    assert builder.build() == {"api_contract": {"count": 1}, "layers": []}
    assert calls == ["api", "layers"]


def test_every_knowledge_dimension_is_independently_callable():
    dimensions = [
        AuthorizationExtractor,
        ConfigUsageExtractor,
        CoreEntityExtractor,
        DependencyExtractor,
        HeatmapExtractor,
        LayerRuleExtractor,
        ModuleTopologyExtractor,
        SemanticExtractor,
    ]
    for dimension in dimensions:
        assert dimension(lambda: "result").extract() == "result"


def test_api_contract_extractor_owns_the_real_extraction_algorithm():
    contract = ApiContractExtractor(QueryStub()).extract()

    assert [(endpoint.method, endpoint.path) for endpoint in contract.endpoints] == [
        ("GET", "/api/users"),
        ("GET", "/api/users/{user_id}"),
    ]
    assert contract.endpoints[1].params == ["user_id"]
    assert contract.endpoints[0].node_id == "handler-1"
    assert contract.endpoints[1].node_id == "handler-1"
    assert contract.endpoints[1].return_type == "User"
    assert contract.endpoints[0].request_headers[0]["name"] == "Authorization"
    assert contract.endpoints[0].request_body["type"] == "UserRequest"
    assert contract.endpoints[0].response_body["type"] == "CommonResult<User>"
    assert [node["name"] for node in contract.endpoints[0].call_chain] == [
        "get_user_by_id",
        "find_user",
    ]
    assert list(contract.resource_groups) == ["users"]


def test_core_entities_are_domain_types_not_methods():
    entities = CoreEntityExtractor(DomainQueryStub()).extract()

    # ProductService is a type but carries no positive entity evidence: the
    # service path and name penalties push it out of the candidate list.
    assert [entity.name for entity in entities] == ["Product"]
    assert all(entity.kind == "class" for entity in entities)
    assert entities[0].field_count == 8
    assert entities[0].language == "java"
    assert entities[0].score_breakdown["annotation_bonus"] == 10


def test_module_topology_extractor_owns_graph_building_and_analysis():
    extractor = ModuleTopologyExtractor(TopologyQueryStub())
    graph = extractor.build_graph()
    topology = extractor.extract(resolution=1.5)

    assert graph["src/users/api.py"]["src/users/service.py"]["weight"] == 2
    assert graph["src/users/service.py"]["src/orders/service.py"]["weight"] == 1
    assert sum(module["file_count"] for module in topology.modules) == 4
    assert 0 <= topology.coupling_score <= 1


class InterfaceSourceStub:
    def functions(self):
        return [
            {"name": "create_client", "kind": "function", "language": "python",
             "file_path": "src/pkg/client.py", "start_line": 3, "is_exported": 0,
             "node_id": "n1", "qualified_name": "src/pkg/client.py::create_client",
             "signature": "create_client(url: str) -> Client"},
            {"name": "_helper", "kind": "function", "language": "python",
             "file_path": "src/pkg/client.py", "start_line": 7},
            {"name": "load", "kind": "function", "language": "python",
             "file_path": "tests/helper.py", "start_line": 1},
            {"name": "hidden", "kind": "function", "language": "python",
             "file_path": "src/internal/secret.py", "start_line": 1},
            {"name": "run", "kind": "function", "language": "python",
             "file_path": "src/pkg/cli.py", "start_line": 1, "visibility": "private"},
            {"name": "fetch", "kind": "method", "language": "typescript",
             "file_path": "src/api.ts", "start_line": 10, "is_exported": 1},
            {"name": "internalFetch", "kind": "function", "language": "typescript",
             "file_path": "src/api.ts", "start_line": 12, "is_exported": 0},
        ]


def test_interface_contract_extractor_keeps_only_the_public_surface():
    entries = InterfaceContractExtractor(InterfaceSourceStub()).extract()
    assert [item["name"] for item in entries] == ["create_client", "fetch"]
    assert entries[0]["node_id"] == "n1"
    assert entries[0]["qualified_name"] == "src/pkg/client.py::create_client"
    assert entries[0]["signature"] == "create_client(url: str) -> Client"


class DeclaredExportStub:
    """A package __init__ that re-exports a class and a function."""

    def package_entry_imports(self):
        return [{
            "file_path": "pkg/__init__.py",
            "signature": "from .core import (\n    Client, create_client as build,\n)",
            "start_line": 1,
        }]

    def symbols_in_file(self, file_path):
        if file_path != "pkg/core.py":
            return []
        return [
            {"id": "c1", "kind": "class", "name": "Client", "qualified_name": "Client",
             "file_path": file_path, "language": "python", "start_line": 3,
             "signature": "class Client", "docstring": "A client."},
            {"id": "f1", "kind": "function", "name": "create_client",
             "qualified_name": "create_client", "file_path": file_path,
             "language": "python", "start_line": 12,
             "signature": "create_client(url: str) -> Client", "docstring": ""},
            {"id": "f2", "kind": "function", "name": "internal", "qualified_name": "internal",
             "file_path": file_path, "language": "python", "start_line": 20},
        ]

    def functions(self):
        raise AssertionError("declared exports must win over inference")

    def caller_edges(self):
        return [{
            "callee_id": "f1", "caller_id": "f2", "caller_name": "internal",
            "caller_qualified_name": "internal", "caller_file": "pkg/core.py",
            "caller_line": 20, "call_line": 25,
        }]


def test_interface_contract_prefers_declared_package_exports():
    entries = InterfaceContractExtractor(DeclaredExportStub()).extract()

    assert [item["name"] for item in entries] == ["Client", "build"]
    assert {item["public_surface"] for item in entries} == {"declared"}
    assert entries[0]["declared_by"] == "pkg/__init__.py"
    assert entries[0]["module"] == "pkg.core"
    # Declared exports stay public even when the package uses them internally.
    assert entries[1]["caller_count"] == 1


class RootSourceStub:
    def functions(self):
        return [
            {"name": "root", "kind": "function", "language": "python",
             "file_path": "pkg/api.py", "start_line": 1, "node_id": "root",
             "qualified_name": "root", "signature": "root()"},
            {"name": "helper", "kind": "function", "language": "python",
             "file_path": "pkg/api.py", "start_line": 5, "node_id": "helper",
             "qualified_name": "helper", "signature": "helper()"},
            {"name": "nested", "kind": "function", "language": "python",
             "file_path": "pkg/api.py", "start_line": 9, "node_id": "nested",
             "qualified_name": "root::nested", "signature": "nested()"},
        ]

    def caller_edges(self):
        return [{
            "callee_id": "helper", "caller_id": "root", "caller_name": "root",
            "caller_qualified_name": "root", "caller_file": "pkg/api.py",
            "caller_line": 1, "call_line": 6,
        }]

    def node_kind(self, qualified_name):
        return "function" if qualified_name == "root" else None


def test_interface_contract_keeps_only_call_graph_roots():
    entries = InterfaceContractExtractor(RootSourceStub()).extract()

    assert [item["name"] for item in entries] == ["root"]
    assert entries[0]["public_surface"] == "root"
    assert entries[0]["caller_count"] == 0


class InstantiatedClassStub:
    def functions(self):
        return [
            {"name": "execute", "kind": "method", "language": "python",
             "file_path": "pkg/service.py", "start_line": 4, "node_id": "m1",
             "qualified_name": "Service::execute", "signature": "execute(self)"},
        ]

    def caller_edges(self):
        return []

    def node_kind(self, qualified_name):
        return "class" if qualified_name == "Service" else None

    def instantiation_edges(self):
        return [{
            "class_name": "Service", "class_qualified_name": "Service",
            "caller_name": "build", "caller_qualified_name": "build",
            "caller_file": "pkg/app.py", "caller_line": 3, "call_line": 3,
        }]


def test_interface_contract_drops_methods_of_internally_instantiated_classes():
    assert InterfaceContractExtractor(InstantiatedClassStub()).extract() == []


def test_interface_contract_serialization_keeps_every_entry():
    entries = [
        {"name": f"entry_{index}", "kind": "function", "file_path": f"pkg/{index}.py",
         "public_surface": "root"}
        for index in range(250)
    ]

    payload = KnowledgeExtractor._serialize_interface(entries)

    assert payload["entry_count"] == 250
    assert len(payload["entries"]) == 250
    assert payload["truncated"] is False
    assert payload["inferred_count"] == 250


class HttpSurfaceStub:
    def functions(self):
        return [
            {"name": "root", "kind": "function", "language": "python",
             "file_path": "pkg/api.py", "start_line": 1, "node_id": "root",
             "qualified_name": "root", "signature": "root()"},
            {"name": "list_orders", "kind": "function", "language": "python",
             "file_path": "pkg/api.py", "start_line": 6, "node_id": "http1",
             "qualified_name": "list_orders", "signature": "list_orders()"},
        ]

    def caller_edges(self):
        return []

    def http_handler_node_ids(self):
        return ["http1"]


def test_interface_contract_does_not_repeat_http_handlers():
    entries = InterfaceContractExtractor(HttpSurfaceStub()).extract()

    assert [item["name"] for item in entries] == ["root"]


class DeclaredHttpHandlerStub(DeclaredExportStub):
    def http_handler_node_ids(self):
        return ["f1"]


def test_declared_export_that_is_an_http_handler_is_left_to_the_api_contract():
    entries = InterfaceContractExtractor(DeclaredHttpHandlerStub()).extract()

    assert [item["name"] for item in entries] == ["Client"]


class JavaBoilerplateSourceStub:
    """A Java POJO whose public surface is buried in bean boilerplate."""

    def functions(self):
        return [
            _java_method("OrderController", "list", "List<Order> ()", "src/main/java/app/OrderController.java", 10),
            _java_method("Order", "Order", "()", "src/main/java/app/Order.java", 5),
            _java_method("Order", "Order", "(String id)", "src/main/java/app/Order.java", 9),
            _java_method("Order", "getId", "String ()", "src/main/java/app/Order.java", 14),
            _java_method("Order", "setId", "void (String id)", "src/main/java/app/Order.java", 18),
            _java_method("Order", "isPaid", "boolean ()", "src/main/java/app/Order.java", 22),
            _java_method("Order", "isEligibleForRefund", "boolean ()", "src/main/java/app/Order.java", 26),
            _java_method("Order", "toString", "String ()", "src/main/java/app/Order.java", 30),
            _java_method("Order", "hashCode", "int ()", "src/main/java/app/Order.java", 34),
            _java_method("Order", "equals", "boolean (Object other)", "src/main/java/app/Order.java", 38),
        ]

    def caller_edges(self):
        return []

    def node_kind(self, qualified_name):
        return "class"

    def instantiation_edges(self):
        return []

    def symbols_in_file(self, file_path):
        return [
            {"id": "f-paid", "kind": "field", "name": "paid", "language": "java",
             "qualified_name": f"{_java_owner('Order')}::paid", "file_path": file_path,
             "start_line": 4, "signature": "boolean paid"},
            {"id": "f-id", "kind": "field", "name": "id", "language": "java",
             "qualified_name": f"{_java_owner('Order')}::id", "file_path": file_path,
             "start_line": 3, "signature": "String id"},
        ]


def _java_owner(class_name):
    return f"app::{class_name}"


def _java_method(owner, name, signature, file_path, line):
    return {
        "id": f"m-{owner}-{name}-{line}",
        "kind": "method",
        "name": name,
        "language": "java",
        "visibility": "public",
        "qualified_name": f"{_java_owner(owner)}::{name}",
        "file_path": file_path,
        "start_line": line,
        "signature": signature,
    }


def test_java_boilerplate_is_not_a_public_interface_root():
    entries = InterfaceContractExtractor(JavaBoilerplateSourceStub()).extract()

    # Only the controller action and the business predicate survive: bean
    # getters/setters, constructors, toString/hashCode/equals and the
    # field-backed ``isPaid`` are compiler/IDE boilerplate.
    assert [item["name"] for item in entries] == ["list", "isEligibleForRefund"]


class _JavaMembers:
    """One Java DTO: fields plus the bean surface a compiler would generate."""

    FILE = "src/main/java/com/example/app/Order.java"
    OWNER = "com.example.app::Order"

    def __init__(self, language="java"):
        self.language = language

    def symbols_in_file(self, file_path):
        def method(name, signature, line, **extra):
            return {"id": f"m-{name}-{line}", "kind": "method", "name": name,
                    "language": self.language, "visibility": "public",
                    "qualified_name": f"{self.OWNER}::{name}", "file_path": file_path,
                    "start_line": line, "signature": signature, **extra}

        return [
            {"id": "c", "kind": "class", "name": "Order", "language": self.language,
             "qualified_name": self.OWNER, "file_path": file_path, "start_line": 1},
            {"id": "f-paid", "kind": "field", "name": "paid", "language": self.language,
             "qualified_name": f"{self.OWNER}::paid", "file_path": file_path,
             "start_line": 5, "signature": "boolean paid"},
            {"id": "f-id", "kind": "field", "name": "id", "language": self.language,
             "qualified_name": f"{self.OWNER}::id", "file_path": file_path,
             "start_line": 4, "signature": "String id"},
            method("Order", "()", 7),
            method("Order", "(String id)", 9),
            method("getId", "String ()", 11),
            method("setId", "void (String id)", 15),
            method("isPaid", "boolean ()", 19),
            method("isEligibleForRefund", "boolean ()", 23),
            method("withNote", "Order (String note)", 27),
            method("toString", "String ()", 31),
            method("hashCode", "int ()", 35),
            method("equals", "boolean (Object other)", 39),
            method("of", "Order (String id)", 43, is_static=1),
            method("getDaysUntil", "long (Order other)", 47, is_static=1),
            # Cache-style service API: property-shaped names, no backing field.
            method("setAdmin", "void (Admin admin)", 51),
            method("getAdmin", "Admin (String username)", 55),
        ]


def test_java_boilerplate_members_are_not_part_of_a_class_contract():
    from codeevolution.analysis.knowledge.public_members import class_members

    members = class_members(
        _JavaMembers().symbols_in_file(_JavaMembers.FILE), _JavaMembers.OWNER
    )

    # Constructors, field-backed bean accessors, Object methods and fluent
    # setters are dropped; business predicates, static factories, static
    # queries and field-less service methods such as setAdmin/getAdmin stay.
    assert [row["name"] for row in members] == [
        "isEligibleForRefund", "of", "getDaysUntil", "setAdmin", "getAdmin",
    ]


def test_non_jvm_languages_keep_property_accessors():
    from codeevolution.analysis.knowledge.public_members import class_members

    members = class_members(
        _JavaMembers(language="python").symbols_in_file(_JavaMembers.FILE),
        _JavaMembers.OWNER,
    )

    # ``getX``/``isX``/``withX`` and the ``Object`` protocol are a declared
    # surface in Python/TypeScript, so the JVM boilerplate rules must not fire.
    names = [row["name"] for row in members]
    assert {"getId", "isPaid", "withNote", "toString", "hashCode"} <= set(names)


def test_jvm_default_package_path_is_not_a_sample_directory():
    from codeevolution.analysis.knowledge.interface_contract import _is_public_path

    # ``com.example`` is the Spring Initializr base package, not docs noise.
    assert _is_public_path("src/main/java/com/example/app/A.java", "java")
    assert _is_public_path("src/main/kotlin/com/example/app/A.kt", "kotlin")
    # Test trees are excluded by the test-path rule, not by path segments.
    from codeevolution.analysis.knowledge.interface_contract import _is_test_path

    assert _is_test_path("src/test/java/com/example/app/ATest.java")
    assert not _is_public_path("src/main/resources/examples/demo.json", "java")
    # Non-JVM layouts still exclude example directories.
    assert not _is_public_path("examples/demo.py", "python")


def test_class_contract_expansion_reuses_the_member_rule():
    """The exported class members and ``member_count`` agree with R4.5."""
    from codeevolution.analysis.knowledge.public_members import class_members

    symbols = _JavaMembers().symbols_in_file(_JavaMembers.FILE)
    members = class_members(symbols, _JavaMembers.OWNER)

    assert all(
        row["name"] not in {"Order", "getId", "setId", "toString", "hashCode", "equals"}
        for row in members
    )
    # ``member_count`` in the knowledge section counts exactly this list.
    assert len(members) == 5


def test_jvm_module_name_is_the_package_not_the_build_layout():
    from codeevolution.analysis.knowledge.interface_contract import _module_name

    assert _module_name("src/main/java/com/example/auth/AuthApplication.java") == "com.example.auth"
    assert _module_name("src/main/kotlin/com/example/app/A.kt") == "com.example.app"
    # Non-JVM layouts keep the previous behaviour.
    assert _module_name("src/pkg/client.py") == "pkg.client"
    assert _module_name("pkg/__init__.py") == "pkg"


class _PolicyStub:
    """Minimal graph so a policy change is observable end-to-end."""

    def functions(self):
        return [
            {"id": "f1", "kind": "function", "name": "public_api", "language": "python",
             "file_path": "src/pkg/api.py", "start_line": 1, "qualified_name": "public_api",
             "signature": "public_api()"},
            {"id": "f2", "kind": "function", "name": "internal_tool", "language": "python",
             "file_path": "src/pkg/internal/tool.py", "start_line": 1,
             "qualified_name": "internal_tool", "signature": "internal_tool()"},
        ]

    def caller_edges(self):
        return []

    def node_kind(self, qualified_name):
        return "function"

    def instantiation_edges(self):
        return []


def test_interface_policy_defaults_match_the_previous_hardcoded_rules():
    from codeevolution.analysis.knowledge.interface_policy import builtin_policy

    policy = builtin_policy().to_dict()

    assert policy["version"] == "interface-policy/v1"
    assert "examples" in policy["excluded_segments"]
    assert policy["accessor_languages"] == ["java", "kotlin", "scala"]
    assert "toString" in policy["object_methods"]
    assert policy["python_source_evidence"] is True


def test_interface_policy_is_editable_and_changes_the_surface():
    from codeevolution.analysis.knowledge.interface_contract import InterfaceContractExtractor
    from codeevolution.analysis.knowledge.interface_policy import InterfacePolicy

    default = InterfaceContractExtractor(_PolicyStub()).extract()
    assert sorted(item["name"] for item in default) == ["public_api"]

    # Excluding ``internal`` was a hardcoded rule; the declaration can drop it.
    relaxed = InterfacePolicy(excluded_segments=["tests", "docs"], origin="test")
    entries = InterfaceContractExtractor(_PolicyStub(), policy=relaxed).extract()

    assert sorted(item["name"] for item in entries) == ["internal_tool", "public_api"]


def test_interface_policy_rejects_malformed_declarations():
    import pytest

    from codeevolution.analysis.knowledge.interface_policy import InterfacePolicy

    with pytest.raises(ValueError):
        InterfacePolicy.from_dict({"excluded_segments": {"a": 1}})
    with pytest.raises(ValueError):
        InterfacePolicy.from_dict({"excluded_segments": [1, 2]})
    with pytest.raises(ValueError):
        InterfacePolicy.from_dict({"python_source_evidence": "yes"})
    with pytest.raises(ValueError):
        InterfacePolicy.from_dict({"version": "interface-policy/v9"})


def test_python_accessor_rules_need_source_evidence(tmp_path):
    from codeevolution.analysis.knowledge.interface_contract import InterfaceContractExtractor

    class Source:
        def read_text(self, path):
            return (
                "class Order:\n"
                "    @property\n"
                "    def total(self):\n"
                "        return self.price\n"
                "\n"
                "    @property\n"
                "    def refundable(self):\n"
                "        return self.paid and self.total > 0\n"
                "\n"
                "    def get_id(self):\n"
                "        return self.id\n"
                "\n"
                "    def get_snapshot(self, snapshot_id):\n"
                "        return self.store.load(snapshot_id)\n"
            )

    class Graph:
        def functions(self):
            rows = [
                ("total", 3, "property"), ("refundable", 7, "property"),
                ("get_id", 10, "getter"), ("get_snapshot", 13, "query"),
            ]
            return [
                {"id": name, "kind": "method", "name": name, "language": "python",
                 "file_path": "pkg/order.py", "start_line": line,
                 "qualified_name": f"Order::{name}", "signature": "(self)"}
                for name, line, _ in rows
            ]

        def caller_edges(self):
            return []

        def node_kind(self, qualified_name):
            return "class" if qualified_name.startswith("Order") else None

        def instantiation_edges(self):
            return []

        def symbols_in_file(self, file_path):
            return []

    entries = InterfaceContractExtractor(Graph(), Source()).extract()
    names = sorted(item["name"] for item in entries)

    # The field-only property and the bean getter go; computed property and a
    # store-reading method that merely looks like a getter stay.
    assert names == ["get_snapshot", "refundable"]

    # Without readable source the surface can only grow, never shrink.
    without = InterfaceContractExtractor(Graph()).extract()
    assert "get_id" in [item["name"] for item in without]
