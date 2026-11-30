"""API mínima do Sistema Biblioteca (projeto de demonstração)."""
from dataclasses import dataclass, field
from datetime import date, timedelta


@dataclass
class Livro:
    isbn: str
    titulo: str
    autor: str
    exemplares: int = 1


@dataclass
class Emprestimo:
    isbn: str
    usuario: str
    inicio: date = field(default_factory=date.today)

    @property
    def devolucao_prevista(self) -> date:
        return self.inicio + timedelta(days=14)


class Acervo:
    def __init__(self) -> None:
        self.livros: dict[str, Livro] = {}
        self.emprestimos: list[Emprestimo] = []

    def cadastrar(self, livro: Livro) -> None:
        self.livros[livro.isbn] = livro

    def emprestar(self, isbn: str, usuario: str) -> Emprestimo:
        livro = self.livros[isbn]
        ativos = sum(1 for e in self.emprestimos if e.isbn == isbn)
        if ativos >= livro.exemplares:
            raise ValueError("sem exemplares disponíveis")
        emprestimo = Emprestimo(isbn, usuario)
        self.emprestimos.append(emprestimo)
        return emprestimo
