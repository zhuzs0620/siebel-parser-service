#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GRAMMAR_DIR="${PROJECT_DIR}/grammars/escript"
OUTPUT_DIR="${PROJECT_DIR}/src/siebel_parser_service/escript/generated"
ANTLR_JAR="${ANTLR_JAR:-${HOME}/.cache/antlr/antlr-4.13.2-complete.jar}"

if [[ ! -f "${ANTLR_JAR}" ]]; then
  printf 'ANTLR 4.13.2 generator not found: %s\n' "${ANTLR_JAR}" >&2
  printf 'Set ANTLR_JAR to the official antlr-4.13.2-complete.jar path.\n' >&2
  exit 2
fi

mkdir -p "${OUTPUT_DIR}"
java -jar "${ANTLR_JAR}" \
  -Dlanguage=Python3 \
  -visitor \
  -listener \
  -Xexact-output-dir \
  -o "${OUTPUT_DIR}" \
  "${GRAMMAR_DIR}/JavaScriptLexer.g4" \
  "${GRAMMAR_DIR}/JavaScriptParser.g4"

cp "${GRAMMAR_DIR}/JavaScriptLexerBase.py" "${OUTPUT_DIR}/JavaScriptLexerBase.py"
cp "${GRAMMAR_DIR}/JavaScriptParserBase.py" "${OUTPUT_DIR}/JavaScriptParserBase.py"
printf '%s\n' 'ANTLR Python parser generated successfully.'
