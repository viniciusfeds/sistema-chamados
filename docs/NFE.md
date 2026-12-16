
## Notas de compra direto da SEFAZ (Distribuição DF-e)

Em **Configurações → Compras**, ligue “Buscar na SEFAZ as notas emitidas contra o CNPJ da empresa” em **Produção**.
Com o certificado A1 já enviado, o Nexus consulta o Ambiente Nacional (NFeDistribuicaoDFe) a cada hora, a partir do
último NSU recebido. As notas aparecem em **Compras → Notas da SEFAZ**.

- No começo a SEFAZ entrega só o **resumo** (fornecedor, valor, data). Com “Dar ciência sozinho” ligado, o Nexus envia
  o evento **Ciência da operação (210210)** e baixa o XML completo pela chave (pode levar uma rodada a mais).
- **Lançar compra** abre a tela de compra já preenchida pelo XML; a nota fica marcada como lançada e a mesma chave não
  é lançada duas vezes.
- **Confirmar operação (210200)**, **Desconheço esta nota (210220)** e **Operação não realizada (210240)** são
  registradas na SEFAZ e não têm volta.
- A SEFAZ bloqueia por 1 hora quem consulta de novo logo depois de “nenhum documento” (rejeição 656); o botão
  “Buscar agora” respeita esse intervalo.
- Na primeira consulta, a SEFAZ devolve as notas dos últimos 90 dias.
