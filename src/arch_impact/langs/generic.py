"""Any other grammar from tree-sitter-language-pack: named function- and class-like nodes, and the names
they use. No imports, so links stay inside the file."""

from __future__ import annotations

import re

from ..model import Symbol
from .base import Extractor, text

DEFINITION = re.compile(r"(function|method|class|struct|interface|trait|enum|module|object)(_definition|_declaration|_item)?$|^(method|class|module)$")
CLASS_LIKE = re.compile(r"class|struct|interface|trait|enum|module|object")


class GenericExtractor(Extractor):
    def visit(self, node, scope: Symbol) -> None:
        name = node.child_by_field_name("name")
        if name is not None and DEFINITION.search(node.type) and text(name).isidentifier():
            kind = "class" if CLASS_LIKE.search(node.type) else "method" if scope.kind == "class" else "function"
            scope = self.add(scope, text(name), kind, node, node.child_by_field_name("body"), exported=True)
        elif node.type.endswith("identifier"):
            self.use(scope, text(node), node)
            return
        self.visit_children(node, scope)
