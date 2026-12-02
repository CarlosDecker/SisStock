(() => {
  const dados = document.body.dataset;
  const estadoUrl = new URL(dados.urlEstado, window.location.href);
  const acompanhaEstoque = dados.versaoEstoque !== undefined;
  if (acompanhaEstoque) {
    estadoUrl.searchParams.set("estoque", dados.painelEstoque ? "painel" : "1");
  }

  const intervalo = acompanhaEstoque ? 5000 : 30000;
  const intervaloAtividade = 30000;
  let ultimaAtividadeEnviada = Date.now();
  let agendamento;
  let agendamentoAtividade;
  let consultando = false;
  let encerrada = false;

  function sessaoEncerrada(resposta) {
    if (resposta.status !== 401) return false;
    encerrada = true;
    clearTimeout(agendamento);
    clearTimeout(agendamentoAtividade);
    window.location.replace(dados.urlLogin);
    return true;
  }

  async function atualizarEstoque() {
    const resposta = await fetch(window.location.href, {
      cache: "no-store",
      headers: { "X-Atualizar-Estoque": "1" },
    });
    if (sessaoEncerrada(resposta) || !resposta.ok || resposta.redirected) return;

    const pagina = new DOMParser().parseFromString(await resposta.text(), "text/html");
    const versao = pagina.body.dataset.versaoEstoque;
    if (!versao) return;

    const secoes = Array.from(document.querySelectorAll("[data-atualizacao]"));
    const trocas = secoes.map((atual) => ({
      atual,
      nova: pagina.querySelector(`[data-atualizacao="${atual.dataset.atualizacao}"]`),
    })).filter(({ atual, nova }) => nova && atual.innerHTML !== nova.innerHTML);

    let filtroEmUso = false;
    for (const { atual, nova } of trocas) {
      if (atual.dataset.atualizacao === "periodo-painel") {
        for (const nome of ["inicio", "fim"]) {
          const campo = atual.elements.namedItem(nome);
          const atualizado = nova.elements.namedItem(nome);
          const valor = campo.value === campo.defaultValue ? atualizado.value : campo.value;
          campo.max = atualizado.max;
          campo.defaultValue = atualizado.defaultValue;
          campo.value = valor;
        }
        continue;
      }
      if (atual instanceof HTMLSelectElement) {
        if (atual === document.activeElement) {
          filtroEmUso = true;
          continue;
        }
        const escolhido = atual.value;
        if (Array.from(nova.options).some((opcao) => opcao.value === escolhido)) {
          nova.value = escolhido;
        }
      }
      const abertos = new Set(Array.from(
        atual.querySelectorAll("details[data-pedido][open]"),
        (item) => item.dataset.pedido,
      ));
      for (const item of nova.querySelectorAll("details[data-pedido]")) {
        item.open = abertos.has(item.dataset.pedido);
      }
      const rolagem = Array.from(atual.querySelectorAll(".tabela-scroll"), (tabela) => tabela.scrollLeft);
      atual.replaceWith(nova);
      nova.querySelectorAll(".tabela-scroll").forEach((tabela, i) => {
        tabela.scrollLeft = rolagem[i] ?? 0;
      });
    }
    if (!filtroEmUso) {
      dados.versaoEstoque = versao;
      document.dispatchEvent(new Event("estoque-atualizado"));
    }
  }

  async function consultarEstado() {
    clearTimeout(agendamento);
    if (encerrada || document.hidden || consultando) return;
    consultando = true;
    try {
      const resposta = await fetch(estadoUrl, { cache: "no-store" });
      if (sessaoEncerrada(resposta) || !resposta.ok || resposta.redirected) return;
      const estado = await resposta.json();
      if (acompanhaEstoque && estado.versao_estoque !== dados.versaoEstoque) {
        await atualizarEstoque();
      }
    } catch {
      // Se a aplicação estiver indisponível, volte a consultar no próximo intervalo.
    } finally {
      consultando = false;
      if (!encerrada && !document.hidden) {
        agendamento = setTimeout(consultarEstado, intervalo);
      }
    }
  }

  function sinalizarAtividade(evento) {
    if (encerrada || !evento.isTrusted || agendamentoAtividade !== undefined) return;
    const espera = Math.max(0, ultimaAtividadeEnviada + intervaloAtividade - Date.now());
    agendamentoAtividade = setTimeout(async () => {
      agendamentoAtividade = undefined;
      if (encerrada) return;
      ultimaAtividadeEnviada = Date.now();
      try {
        const resposta = await fetch(dados.urlAtividade, {
          method: "POST",
          headers: { "X-CSRF-Token": dados.csrf },
        });
        sessaoEncerrada(resposta);
      } catch {
        // Uma falha de conexão pode ser recuperada com a próxima interação.
      }
    }, espera);
  }

  document.addEventListener("pointerdown", sinalizarAtividade);
  document.addEventListener("keydown", sinalizarAtividade);
  document.addEventListener("input", sinalizarAtividade);
  document.addEventListener("wheel", sinalizarAtividade, { passive: true });
  document.addEventListener("visibilitychange", consultarEstado);
  window.addEventListener("pageshow", consultarEstado);
  agendamento = setTimeout(consultarEstado, intervalo);
})();
