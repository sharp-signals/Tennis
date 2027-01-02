# CHANGE-2027-01-02-260 · Contexto competitivo e comparações pré-jogo

Nível 3. Base 89158574. A execução 53260365168 mostrou duas vitórias
da Taça Davis com crédito de categoria 500 na forma recente de Macháč
e Zverev. Pela política acordada, tratar a Taça Davis como registo
factual, também no H2H do fornecedor. Geração 25, mantendo a 24 como
histórica. Preservar os contratos aprovados, os dados brutos, o ranking
oficial e todas as previsões anteriores. Os hashes dos ficheiros de
origem usam as quebras de linha LF do Git em Windows e Linux.

## Comparação isolada

O resumo versionado da execução guarda context_trials_v1 por ID de
observação nova, no lado A. A previsão original é verificada a 0,000001.
Erros do ensaio ficam identificados, sem eliminar o relatório. O ensaio
não usa o mercado e não altera as odds, os sinais, os intervalos ou o
registo de paper trading. Cada alternativa é comparada isoladamente.
Consultar o resumo no commit da execução, pois o ficheiro latest é renovado.

- gradual mantém o consenso. No conflito, limita serviço e resposta a
  37,5% da soma absoluta das principais e, na WTA, a superfície à maior
  das principais. Mantém o limite conjunto.
- mixed exige jogos principais dos dois lados, com amostra unilateral
  de um a cinco Challenger. Multiplica saldo e margem separadamente por
  n/6, preservando as outras características e recalculando a forma.
- intermediate testa limite absoluto 0,20 e metade da distância do
  limite de oposição atual até 100%. unlimited remove só estes dois limites.

## Reconstituição de 2024 a 2026

15 073 linhas de características guardadas antes da exclusão da Davis.
Variação do Brier apenas nos jogos com alteração acima de 0,000001.
Valores negativos indicam melhoria. Não é uma validação da geração 25.

| Ensaio | Jogos | 2024 | 2025 | 2026 |
|---|---:|---:|---:|---:|
| ATP gradual | 1370 | −0,000580 | −0,000113 | −0,000298 |
| WTA gradual | 1270 | −0,000814 | −0,000641 | −0,000703 |
| ATP mixed | 1799 | +0,000180 | +0,000484 | −0,000932 |
| ATP intermediate | 106 | −0,000815 | −0,000034 | −0,000053 |
| ATP unlimited | 106 | −0,005669 | −0,002091 | −0,002155 |

O perfil misto chegou a deslocar uma previsão em 15,41 pontos percentuais.
Sem promoção. Avaliar com novos jogos concluídos em campo, por circuito,
versão e perfil, sem duplicar jogos ou misturar regras de seleção.

## Cobertura e reversão

O resumo separa calendário, conflitos de identidade, rondas provisórias,
janela temporal, início, categoria e política. Um jogo ausente de todas
as fontes não pode ser certificado por estes contadores. Testar com
pytest, Ruff, CI e build contextual. Reverter o código e os contratos em
conjunto, preservando os registos e reconhecendo a geração 25 no histórico
caso já existam observações.
