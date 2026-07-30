import tempfile
import unittest
from pathlib import Path

from siebel_parser_service.models import TaskContext
from siebel_parser_service.parser_engine import ParserEngine
from siebel_parser_service.sif_extractor import SIF_EXTRACTOR_VERSION, extract_objects


class SifExtractorTest(unittest.TestCase):
    def test_extracts_all_supported_object_types(self):
        source = """<?xml version="1.0" encoding="UTF-8"?>
        <REPOSITORY>
          <BUSINESS_COMPONENT NAME="Member BC" TABLE="S_CONTACT">
            <FIELD NAME="Id" COLUMN="ROW_ID" />
          </BUSINESS_COMPONENT>
          <BUSINESS_SERVICE NAME="Member Service" CLASS="CSSService" />
          <WORKFLOW_PROCESS NAME="Member Process"><WF_STEP NAME="Start" TYPE="Start" /></WORKFLOW_PROCESS>
          <BUSINESS_OBJECT NAME="Member BO" />
          <TABLE NAME="S_CONTACT"><COLUMN NAME="ROW_ID" TYPE="VARCHAR" /></TABLE>
          <INTEGRATION_OBJECT NAME="Member IO" />
          <APPLET NAME="Member Applet" BUSINESS_COMPONENT="Member BC" />
          <VIEW NAME="Member View" BUSINESS_OBJECT="Member BO" />
          <RUNTIME_EVENT NAME="Member Changed" />
        </REPOSITORY>
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "objects.sif"
            path.write_text(source, encoding="utf-8")
            objects = extract_objects(path)
        self.assertEqual(9, len(objects))
        self.assertEqual(
            {"BC", "BS", "WORKFLOW", "BO", "TABLE", "INTEGRATION_OBJECT", "APPLET", "VIEW", "RUNTIME_EVENT"},
            {item.object_type for item in objects},
        )

    def test_preserves_multiline_escript_attribute_source(self):
        source = '''<?xml version="1.0" encoding="UTF-8"?>
<REPOSITORY>
  <BUSINESS_SERVICE NAME="Member Service">
    <BUSINESS_SERVICE_SERVER_SCRIPT
      NAME="Run"
      PROGRAM_LANGUAGE="JS"
      SCRIPT="function Run(Inputs:PropertySet, Outputs:PropertySet)
{
  // The next statement must remain on a separate line.
  Outputs.SetProperty(&quot;Status&quot;, &quot;OK&quot;);
}"
      SEQUENCE="1">
    </BUSINESS_SERVICE_SERVER_SCRIPT>
  </BUSINESS_SERVICE>
</REPOSITORY>
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "service.sif"
            path.write_text(source, encoding="utf-8")
            service = extract_objects(path, object_types=["BS"])[0]

        script = service.metadata["scripts"][0]
        self.assertIn("// The next statement must remain on a separate line.\n", script["code"])
        self.assertEqual("Run", script["method_name"])
        self.assertEqual(7, script["start_line"])
        self.assertEqual(11, script["end_line"])

    def test_extracts_workflow_step_implementation_and_io_arguments(self):
        source = '''<?xml version="1.0" encoding="UTF-8"?>
<REPOSITORY>
  <WORKFLOW_PROCESS NAME="Member Process">
    <WF_STEP NAME="Load Member" TYPE="TASK"
      BUSINESS_SERVICE_NAME="Member Service" BUSINESS_SERVICE_METHOD="Load">
      <WF_STEP_I_O_ARGUMENT NAME="MemberId" INPUT_FLAG="I" TYPE="PROPERTY"
        PROPERTY_NAME="Member Id" SEQUENCE="1" />
      <WF_STEP_I_O_ARGUMENT NAME="O:Status" INPUT_FLAG="O" TYPE="ARGUMENT"
        OUTPUT_ARG="Status" PROPERTY_NAME="Result Status" SEQUENCE="2" />
    </WF_STEP>
  </WORKFLOW_PROCESS>
</REPOSITORY>
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workflow.sif"
            path.write_text(source, encoding="utf-8")
            workflow = extract_objects(path, object_types=["WORKFLOW"])[0]

        step = workflow.metadata["steps"][0]
        self.assertEqual(SIF_EXTRACTOR_VERSION, workflow.metadata["extractor_version"])
        self.assertEqual("Member Service", step["business_service_name"])
        self.assertEqual("Load", step["business_service_method"])
        self.assertEqual("Member Id", step["input_arguments"][0]["property_name"])
        self.assertEqual("Status", step["output_arguments"][0]["output_argument"])

    def test_extractor_version_is_part_of_revision_fingerprint(self):
        source = '<REPOSITORY><WORKFLOW_PROCESS NAME="Sample" /></REPOSITORY>'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workflow.sif"
            path.write_text(source, encoding="utf-8")
            first = extract_objects(path, object_types=["WORKFLOW"])[0]
            second = extract_objects(path, object_types=["WORKFLOW"])[0]

        self.assertEqual(first.source_hash, second.source_hash)
        self.assertEqual(SIF_EXTRACTOR_VERSION, first.metadata["extractor_version"])


class ParserEngineTest(unittest.TestCase):
    def setUp(self):
        self.engine = ParserEngine()

    def context(self, object_type, metadata):
        return TaskContext(
            task_id="TASK-1",
            task_item_id="ITEM-1",
            object_identity_id="IDENTITY-1",
            object_revision_id="REVISION-1",
            object_type=object_type,
            object_name="Sample",
            raw_content=None,
            metadata=metadata,
        )

    def test_workflow_builds_mermaid(self):
        outcome = self.engine.parse(self.context("WORKFLOW", {
            "steps": [
                {"name": "Start"},
                {
                    "name": "Load Member",
                    "type": "TASK",
                    "business_service_name": "Member Service",
                    "business_service_method": "Load",
                    "input_arguments": [{"name": "MemberId", "property_name": "Member Id"}],
                    "output_arguments": [{"output_argument": "Status", "property_name": "Status"}],
                },
                {"name": "End"},
            ],
            "connectors": [
                {"from_step": "Start", "to_step": "Load Member"},
                {"from_step": "Load Member", "to_step": "End"},
            ],
        }))
        self.assertEqual("SUCCESS", outcome.status)
        self.assertIn("N0 --> N1", outcome.mermaid_text)
        self.assertIn("Member Service.Load", outcome.mermaid_text)
        service_edge = next(
            edge for edge in outcome.call_edges
            if edge.edge_type == "INVOKES_BUSINESS_SERVICE"
        )
        self.assertEqual("MemberId", service_edge.input_mappings[0]["name"])
        self.assertEqual("Status", service_edge.output_mappings[0]["output_argument"])

    def test_workflow_nodes_follow_connector_order(self):
        outcome = self.engine.parse(self.context("WORKFLOW", {
            "steps": [
                {"name": "End", "type": "END"},
                {"name": "Decision", "type": "DECISION_POINT"},
                {
                    "name": "Load Member",
                    "type": "TASK",
                    "business_service_name": "Member Service",
                    "business_service_method": "Load",
                },
                {"name": "Start", "type": "START"},
            ],
            "connectors": [
                {"from_step": "Start", "to_step": "Load Member"},
                {"from_step": "Load Member", "to_step": "Decision"},
                {"from_step": "Decision", "to_step": "End"},
            ],
        }))

        self.assertEqual(
            ["Start", "Load Member", "Decision", "End"],
            [node["name"] for node in outcome.workflow_graph["nodes"]],
        )
        self.assertEqual([1, 2, 3, 4], [node["flow_order"] for node in outcome.workflow_graph["nodes"]])
        self.assertIn('N2{"Decision"}', outcome.mermaid_text)
        self.assertIn("Member Service.Load", outcome.mermaid_text)

    def test_escript_builds_ast_and_semantic_operations(self):
        outcome = self.engine.parse(self.context("BS", {
            "scripts": [{
                "name": "Run",
                "language": "JS",
                "code": '''function Run(Inputs:PropertySet, Outputs:PropertySet) {
  var workflowService = TheApplication().GetService("Workflow Process Manager");
  Inputs.SetProperty("ProcessName", "Member Process");
  workflowService.InvokeMethod("RunProcess", Inputs, Outputs);
}''',
            }],
        }))
        self.assertEqual("SUCCESS", outcome.status)
        self.assertEqual("READY", outcome.usage_status)
        self.assertGreater(len(outcome.scripts[0].ast_nodes), 0)
        run_workflow = next(
            operation
            for operation in outcome.scripts[0].operations
            if operation.operation_type == "RUN_WORKFLOW"
        )
        self.assertEqual("Member Process", run_workflow.target_name)
        self.assertTrue(any(
            edge.edge_type == "RUNS_WORKFLOW"
            for edge in outcome.scripts[0].call_edges
        ))

    def test_bs_script_links_service_and_business_component_dependencies(self):
        outcome = self.engine.parse(self.context("BS", {
            "scripts": [{
                "name": "Process",
                "language": "JS",
                "code": '''function Process(Inputs:PropertySet, Outputs:PropertySet) {
  var memberBO = TheApplication().GetBusObject("Loyalty");
  var memberBC = memberBO.GetBusComp("Member");
  memberBC.SetFieldValue("Status", "Active");
  var pointsService = TheApplication().GetService("Points Service");
  pointsService.InvokeMethod("Calculate", Inputs, Outputs);
}''',
            }],
        }))

        edges = outcome.scripts[0].call_edges
        bc_edge = next(edge for edge in edges if edge.edge_type == "ACCESSES_BUSINESS_COMPONENT")
        service_edge = next(edge for edge in edges if edge.edge_type == "INVOKES_BUSINESS_SERVICE")
        self.assertEqual("BC:Member", bc_edge.target_node_key)
        self.assertEqual("BS:Points%20Service:Calculate", service_edge.target_node_key)
        self.assertEqual("Inputs", service_edge.input_mappings[0]["source"])
        self.assertEqual("Outputs", service_edge.output_mappings[0]["source"])

        write_field = next(
            operation for operation in outcome.scripts[0].operations
            if operation.operation_type == "WRITE_FIELD"
        )
        self.assertEqual("Member", write_field.target_name)
        self.assertEqual("SetFieldValue", write_field.method_name)

    def test_non_escript_language_requires_review(self):
        outcome = self.engine.parse(self.context("BS", {
            "scripts": [{"name": "Legacy", "language": "SBL", "code": "Sub Legacy\nEnd Sub"}],
        }))

        self.assertEqual("PARTIAL_SUCCESS", outcome.status)
        self.assertEqual("ESCRIPT_LANGUAGE_UNSUPPORTED", outcome.diagnostics[0].code)

    def test_identical_script_sources_have_distinct_ast_namespaces(self):
        source = "function Run() { return true; }"
        outcome = self.engine.parse(self.context("BS", {
            "scripts": [
                {"name": "First", "language": "JS", "code": source},
                {"name": "Second", "language": "JS", "code": source},
            ],
        }))

        first_keys = {node.node_key for node in outcome.scripts[0].ast_nodes}
        second_keys = {node.node_key for node in outcome.scripts[1].ast_nodes}
        self.assertTrue(first_keys.isdisjoint(second_keys))

    def test_bc_with_fields_builds_ready_schema_candidate(self):
        outcome = self.engine.parse(self.context("BC", {
            "table_name": "S_CONTACT",
            "fields": [{"name": "Id", "column": "ROW_ID"}],
        }))

        self.assertEqual("SUCCESS", outcome.status)
        self.assertEqual("S_CONTACT", outcome.schema_candidates[0].table_name)
        self.assertEqual("Sample", outcome.schema_candidates[0].entity_name)
        self.assertTrue(any(
            edge.edge_type == "MAPS_TO_TABLE"
            and edge.target_node_key == "TABLE:S_CONTACT"
            for edge in outcome.call_edges
        ))

    def test_bs_method_signature_is_available_on_graph_node(self):
        outcome = self.engine.parse(self.context("BS", {
            "methods": [{
                "name": "Load",
                "arguments": [
                    {"name": "MemberId", "type": "Input", "data_type": "String"},
                    {"name": "Status", "type": "Output", "data_type": "String"},
                ],
            }],
            "scripts": [],
        }))

        method_node = next(node for node in outcome.call_nodes if node.node_type == "BS_METHOD")
        self.assertEqual("MemberId", method_node.metadata["input_arguments"][0]["name"])
        self.assertEqual("Status", method_node.metadata["output_arguments"][0]["name"])

    def test_unknown_type_requires_review(self):
        outcome = self.engine.parse(self.context("VIEW", {}))

        self.assertEqual("PARTIAL_SUCCESS", outcome.status)
        self.assertEqual("TYPE_SPECIFIC_SEMANTICS_PENDING", outcome.diagnostics[0].code)


if __name__ == "__main__":
    unittest.main()
