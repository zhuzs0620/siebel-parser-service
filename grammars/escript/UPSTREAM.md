# eScript Grammar Provenance

The JavaScript grammar and Python base classes in this directory are derived from
`antlr/grammars-v4` commit `7d16f6dd457301340d0ae11e7d9d03269f682afd`:

`javascript/javascript/JavaScriptLexer.g4`
`javascript/javascript/JavaScriptParser.g4`
`javascript/javascript/Python3/JavaScriptLexerBase.py`
`javascript/javascript/Python3/JavaScriptParserBase.py`

Upstream license: MIT. The complete notice remains in both grammar files.

Local changes:

- transformed universal `this.*` predicates to Python `self.*` predicates;
- added Siebel ST eScript type annotations for variables, parameters, and return types;
- added Siebel by-reference function parameters such as `&errorCode`;
- added the Siebel eScript `goto` statement;
- generated the checked-in Python target with ANTLR 4.13.2.

Generated files under `src/siebel_parser_service/escript/generated` must not be
edited manually. Regenerate them with `scripts/generate_escript_parser.sh`.
