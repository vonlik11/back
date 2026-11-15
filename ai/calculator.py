"""Bounded arithmetic for model tool calls; never executes Python code."""
import ast
from decimal import Decimal, localcontext


def calculate(expression: str) -> str:
    if not isinstance(expression, str) or len(expression) > 300:
        raise ValueError("Expression must contain at most 300 characters")
    tree = ast.parse(expression, mode="eval")
    if len(list(ast.walk(tree))) > 100:
        raise ValueError("Expression is too complex")

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = Decimal(ast.get_source_segment(expression, node))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp):
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Add):
                value = left + right
            elif isinstance(node.op, ast.Sub):
                value = left - right
            elif isinstance(node.op, ast.Mult):
                value = left * right
            elif isinstance(node.op, ast.Div):
                value = left / right
            elif isinstance(node.op, ast.Pow) and right == int(right) and abs(right) <= 12:
                value = left ** int(right)
            else:
                raise ValueError("Use +, -, *, / and integer powers up to 12")
        else:
            raise ValueError("Only numbers and arithmetic are allowed")
        if not value.is_finite() or abs(value) > Decimal("1e100"):
            raise ValueError("Result out of range")
        return value

    with localcontext() as context:
        context.prec = 28
        return str(visit(tree.body))
