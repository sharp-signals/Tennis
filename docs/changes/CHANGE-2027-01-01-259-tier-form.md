# CHANGE-2027-01-01-259 · Transferência de forma Challenger → ATP

Level 3, geração 24, observação experimental. O objetivo é distinguir o
nível de cada resultado sem alterar previsões antigas ou utilizar odds.
O ajuste entra na forma recente antes da hierarquia e do calibrador.
Não altera a força estrutural, o H2H, a WTA ou as regras dos verdes.

## Decisão

Janela de 90 dias. Um lado tem pelo menos seis Challenger e zero jogos de
quadro principal ATP. Com seis referências de ranking por lado e adversário
com seis ou mais jogos ATP e pelo menos 60% de atividade ATP, usa-se
resultado menos referência r/(r+100), onde r é a posição do adversário.
O resultado vale 1 na vitória e 0 na derrota. Sem ranking não há resíduo.
Multiplicar pela categoria e pelo decaimento com meia-vida de 60 dias.
Challenger 0,35, ATP 250 0,80, ATP 500 0,90, Masters e Slam 1.
Qualificação explicitamente marcada 0,50 ou 0,60 em Slam, quando presente.
Não existe cobertura histórica completa de qualificações.

Diferença dos totais dividida por seis. Coeficiente experimental de 0,27
na escala da família, próximo de 0,044 / (0,373 × 0,405 × 1,068) no ensaio
de forma. Correção de −0,035 por unidade do saldo Challenger para contrariar
a inclinação local de 0,109 face a 0,093 no principal. São parâmetros
experimentais, não percentagens de vitória nem quotas fixas da família.

Na ausência desse perfil completo, se o adversário tiver atividade ATP,
recalcula-se a família com fiabilidade gradual até seis jogos nos saldos
e margens unilaterais curtos. Não se acumulam os dois ajustes. Limite de
0,15 na escala interna e de 75% do sinal quando há oposição. O relatório
identifica a correção separadamente. Preservam-se os sinais ajustados
originais de categoria e as equações existentes fora destes perfis.

## Evidência e limites

Reconstituição cronológica TennisMyLife 2022–26, quadros principais 2024–26
com ranking estrutural, mesmos jogos e calibrador que no ensaio anterior.
Descartada a redução geral de margens e resultados, que piorou o Brier
nas três épocas de transição. Descartada também a redução indiscriminada
para amostras curtas quando ambos já têm jogos ATP.

Variação do Brier da versão proposta em relação à geração 23. Negativo é melhor.

| Grupo | Jogos | Alterados | Variação |
|---|---:|---:|---:|
| ATP | 7 587 | 336 | −0,000015 |
| Transições | 1 168 | 215 | −0,000092 |
| Transições sem ATP recente | 219 | 215 | −0,000492 |
| Transições para ATP 250 | 528 | 102 | −0,000060 |
| Challenger favorito da casa | 113 | 16 | +0,000237 |

A seleção das variantes reutiliza o histórico. O ganho é pequeno, sem
certificação fora da amostra. Acompanhar os jogos novos, sobretudo quando
o jogador Challenger é favorito. Identificar os dois testes A/B pela nova
referência e pelo novo identificador de configuração, sem refit dos candidatos.
Reversão pelo revert integral da mudança, mantendo separados os registos
de cada geração. Sem autorização para execução real.

## Mudança de ano

Em 01/01/2027 o build da main e o da PR falharam na promoção estrutural
ATP. A origem publicou dados ongoing sem o ficheiro anual. O replay
usava nove anos em vez de dez. Recuperar o ano anterior à janela apenas
nos circuitos sem arquivo do ano corrente, preservar ongoing e invalidar
a cache de replay alterada. O teste de promoção mantém o critério original.

O novo replay com dez anos continuou sem aprovar a promoção. Se a avaliação
estatística válida recusar qualquer das duas etapas ATP, conservar em conjunto
os contratos versionados de combinação e incerteza. Registar o motivo e as
métricas em promotion-decision.json e no resumo. Erros técnicos continuam
fatais. Exportação, A/B e verificações de integridade continuam obrigatórios.
