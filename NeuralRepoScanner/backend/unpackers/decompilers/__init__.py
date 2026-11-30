"""Subpacote de descompiladores (v2) — recupera fonte legivel de binarios
gerenciados/congelados (.NET / Java / Python congelado).

Vazio de proposito: os submodulos (`external_tool`, `dotnet_decompiler`,
`java_decompiler`, `python_decompiler`) sao importados diretamente, e o
router despacha por objeto-modulo. Manter este `__init__` sem re-exports
preserva o seam patchavel dos testes (cada decompilador importa de
`.external_tool` por nome nu, sem qualificar pelo pacote).
"""
