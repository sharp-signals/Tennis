# CHANGE-2027-01-01-256 · Leitura do cabeçalho

Mostrar o ranking atual da observação de cada jogador, com N/D se faltar.
Distinguir ausência de cotação e EV conservador positivo retido para revisão.
Retirar a sugestão de handicap quando só existe valor central no lado oposto.
Manter intactos o cálculo, as regras de decisão e as previsões guardadas.

Verificação com tests.test_contextual_shadow_report_v2 e os relatórios de 1 de janeiro.
