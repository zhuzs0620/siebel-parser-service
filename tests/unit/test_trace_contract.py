import unittest

from siebel_parser_service.models import TaskContext
from siebel_parser_service.parser_engine import ParserEngine
from siebel_parser_service.trace_contract import build_trace_publication


class TraceContractTest(unittest.TestCase):
    def setUp(self):
        self.engine = ParserEngine()

    def test_workflow_is_published_as_ordered_code_ir(self):
        context = TaskContext(
            task_id="TASK-1",
            task_item_id="ITEM-1",
            object_identity_id="IDENTITY-1",
            object_revision_id="REVISION-1",
            object_type="WORKFLOW",
            object_name="Member Process",
            raw_content="<WORKFLOW_PROCESS NAME=\"Member Process\" />",
            metadata={
                "steps": [
                    {"name": "End", "type": "END"},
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
                    {"from_step": "Load Member", "to_step": "End"},
                ],
            },
            source_hash="a" * 64,
        )
        outcome = self.engine.parse(context)

        publication = build_trace_publication(
            context,
            outcome,
            result_id="RESULT-1",
            project_id="PROJECT-DEFAULT",
            namespace="0-C001/siebel-loyalty-migration",
            parser_version="0.6.0",
        )

        self.assertEqual("1.0.0", publication.package["contractVersion"])
        self.assertEqual(4, len(publication.code_elements))
        self.assertEqual(
            ["Start", "Load Member", "End"],
            [
                record.node["payload"]["symbols"][0]
                for record in publication.code_elements
                if record.element_type == "STEP"
            ],
        )
        self.assertTrue(publication.semantic_facts)
        self.assertTrue(publication.package["candidateEdges"])
        self.assertTrue(all(
            record.node["lifecycle"]["status"] == "approved"
            for record in publication.code_elements
        ))

    def test_partial_parse_is_never_published_as_approved(self):
        context = TaskContext(
            task_id="TASK-2",
            task_item_id="ITEM-2",
            object_identity_id="IDENTITY-2",
            object_revision_id="REVISION-2",
            object_type="WORKFLOW",
            object_name="Incomplete Process",
            raw_content="<WORKFLOW_PROCESS NAME=\"Incomplete Process\" />",
            metadata={"steps": [], "connectors": []},
            source_hash="b" * 64,
        )
        outcome = self.engine.parse(context)

        publication = build_trace_publication(
            context,
            outcome,
            result_id="RESULT-2",
            project_id="PROJECT-DEFAULT",
            namespace="0-C001/siebel-loyalty-migration",
            parser_version="0.6.0",
        )

        self.assertEqual("PARTIAL_SUCCESS", outcome.status)
        self.assertEqual(
            "candidate",
            publication.code_elements[0].node["lifecycle"]["status"],
        )
        self.assertEqual(1, len(publication.package["diagnostics"]))
