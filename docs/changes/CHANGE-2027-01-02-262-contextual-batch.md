# CHANGE-2027-01-02-262 · Cobertura e validação contextual

## Objetivo e limites

Corrigir a seleção do mercado, os ensaios e a exclusão de encontros de seleções. Verificar calendário, dependências e divergências. Sem alterar coeficientes, limiares de sinal ou usar o mercado na previsão. Sem reescrever previsões anteriores.

## Implementação

- Mercado, pré-visualização e publicação acompanham o lote da execução, sem corte geral de 50. O limite de liquidação continua em 50. Só entram jogos iminentes recuperados da mesma configuração. Os preços anteriores servem para comparação histórica.
- Os ensaios leem a previsão guardada. Uma falha experimental gera aviso sem mudar a previsão.
- Na descoberta, comparar os singulares do calendário diário dos torneios aceites. Registar ausências por confirmar, sem recuperar automaticamente jogos potencialmente cancelados. O fornecedor tem de confirmar a identidade e o horário.
- Política factual v2 e geração 26. Excluir Billie Jean King Cup e designações anteriores do cálculo contextual, mantendo a geração 25 auditável. Os coeficientes existentes mantêm-se.
- Registar as dependências materiais e as razões da revisão de mercado por observação.

## Verificação do lote de 2 de janeiro às 12h54 UTC

Na simulação local sem consultas externas, 44 dos 47 registos chegam à fila de mercado, em vez de 5. Três não têm dados principais suficientes. As cinco cotações atuais guardadas apenas permitem verificar três casos sem vantagem e duas revisões, Travaglia–Bu (10,43 pontos percentuais) e Dolehide–Selekhmeteva (13,51). Em ambos falta também comparabilidade nas famílias principais.

Probabilidade do primeiro jogador com todas as famílias e retirando a mais influente no teste de sensibilidade. Valores do relatório original, sem recalibração.

| Encontro | Família retirada | Completo | Sem a família |
|---|---|---:|---:|
| Tien – Machac | Estrutura | 56,0% | 49,1% |
| Quinn – Virtanen | Estrutura | 42,2% | 50,9% |
| Mandlik – Ku | Estrutura | 41,0% | 50,6% |
| Kasatkina – Rakhimova | Forma | 44,7% | 52,8% |

As inversões justificam acompanhamento. Não demonstram por si só erro nos pesos. Rever no próximo lote as cotações efetivamente obtidas, os erros dos ensaios e o calendário de Brisbane. A ausência simultânea nas fontes não é detetável por este controlo.

Reversão pelo commit da alteração, preservando a compatibilidade das gerações que já tenham observações guardadas.
