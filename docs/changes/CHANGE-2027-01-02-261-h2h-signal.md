# CHANGE-2027-01-02-261 · Apoio isolado do confronto direto

Base 5b1be7b5. Alteração de triagem e apresentação. Um preço conservador
positivo contra o favorito estrito do modelo fica amarelo quando só o
confronto direto o apoia e há menos de dois encontros competitivos
confirmados. Uma amostra desconhecida também não confirma o sinal.
Contar apenas eligible_matches, nunca o total factual. Dois encontros
não garantem verde. Continuam a aplicar-se os outros controlos.

Mostrar a razão no cabeçalho, detalhe e notificações. Conservar o valor
esperado e ocultar as propostas de entrada. Não modificar preços,
probabilidades, pesos, registos históricos ou marcações manuais.

Simulação de 160 registos, com as últimas cotações guardadas por ID,
usando a mesma versão de cálculo nos dois lados da comparação. Mudaram
apenas duas versões de Borges–Báez, ambas com um único jogo em relva.
Dos 27 relatórios das 06h30 de 2 de janeiro, Medvedev continua verde.
Esta comparação verifica o filtro e não demonstra ganho de rentabilidade.
Reversão pelo commit da alteração, sem reescrever o histórico.
