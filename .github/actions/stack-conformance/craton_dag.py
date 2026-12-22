"""Allowed non-Core runtime edges for Craton's eleven private libraries."""

OWNERS = {
    'craton-num': {'craton-code'},
    'craton-flow': {'craton-code', 'craton-num'},
    'craton-index': {'craton-code', 'craton-num'},
    'craton-logic': {'craton-code'},
    'craton-space': {'craton-code', 'craton-index', 'craton-num'},
    'craton-prob': {'craton-code', 'craton-num'},
    'craton-crypto': {'craton-num'},
    'craton-opt': {'craton-num'},
    'craton-verify': {'craton-num'},
}
