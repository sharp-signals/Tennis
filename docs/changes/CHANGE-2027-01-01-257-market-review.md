# CHANGE-2027-01-01-257 · Triagem de divergências

Level 2. Separar o diagnóstico de mercado fora do intervalo do bloqueio
de um sinal conservador. Com margem positiva, EV conservador positivo
implica que a probabilidade sem margem é inferior ao limite do modelo.

Manter revisão fora do intervalo se a distância total atingir 10 pontos
percentuais ou se as duas famílias principais não estiverem observadas
com jogos recentes de circuito principal para ambos. O limiar é provisório,
não foi otimizado para resultados. Preservar os restantes vetos.
Sem alterações de probabilidades, regras de PAPER ou execução automática.

Na amostra de 50 relatórios de 01/01, só Medvedev muda para verde.
A 8 pp permaneceria amarelo. Verificar a regra em amostra futura independente.

Experiência isolada com scripts.audit_contextual_paired_form para remover
comparações unilaterais de resultados e competitividade. Confirmar primeiro
a reprodução de cada previsão congelada. O teste utiliza a categoria C dos
registos TennisMyLife desta execução como indicador de Challenger, mantém
as restantes categorias como no conjunto original e não corrige a Davis.
Não promover antes de testar com resultados cronológicos ATP e WTA.

Reversão pelo revert da alteração de reporting. Os registos originais ficam intactos.
