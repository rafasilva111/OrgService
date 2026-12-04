"""Print a ``.docx`` template's Jinja source, or its variables.

    python -m file_writer_service                       # the templates shipped
    python -m file_writer_service minuta_compra_venda   # its Jinja source
    python -m file_writer_service --variables minuta_compra_venda
    python -m file_writer_service path/to/other.docx
"""

import argparse
from pathlib import Path

from file_writer_service.document_templates import template_codes, template_path
from file_writer_service.source import template_lines, template_variables


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="file_writer_service", description=__doc__.splitlines()[0])
    parser.add_argument("template", nargs="?", help="a template code, or a .docx path")
    parser.add_argument("--variables", action="store_true", help="list the variables only")
    args = parser.parse_args(argv)
    if not args.template:
        print("\n".join(template_codes()))
        return
    path = Path(args.template) if args.template.endswith(".docx") else template_path(args.template)
    if args.variables:
        print("\n".join(template_variables(path)))
        return
    part = None
    for line in template_lines(path):
        if line.part != part:
            part = line.part
            print(f"── {part} " + "─" * 60)
        print(line.text)


if __name__ == "__main__":
    main()
