// Categorização simples de despesas por palavra-chave (projeto de demonstração).
const REGRAS = [
  { categoria: "Alimentação", palavras: ["mercado", "restaurante", "padaria"] },
  { categoria: "Transporte", palavras: ["uber", "combustível", "ônibus"] },
  { categoria: "Moradia", palavras: ["aluguel", "condomínio", "energia"] },
];

export function categorizar(descricao) {
  const texto = descricao.toLowerCase();
  const regra = REGRAS.find((r) => r.palavras.some((p) => texto.includes(p)));
  return regra ? regra.categoria : "Outros";
}
