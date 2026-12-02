function urlConsultaProduto(campo, codigo, incluirInativos = false) {
  const url = new URL(campo.dataset.urlProduto, window.location.origin);
  url.searchParams.set("codigo", codigo);
  if (incluirInativos) url.searchParams.set("inativos", "1");
  return url;
}

function iniciarBuscaProdutos(formulario, resultados, selecionar) {
  let buscaPendente;
  formulario.addEventListener("submit", async (evento) => {
    evento.preventDefault();
    buscaPendente?.abort();
    const controle = new AbortController();
    buscaPendente = controle;
    const url = new URL(formulario.dataset.url, window.location.origin);
    url.searchParams.set("q", formulario.elements.q.value.trim());
    resultados.textContent = "Buscando...";
    try {
      const resposta = await fetch(url, { signal: controle.signal });
      if (!resposta.ok || resposta.redirected) throw new Error();
      const { produtos } = await resposta.json();
      if (controle.signal.aborted) return;
      resultados.textContent = produtos.length ? "" : "Nenhum produto encontrado.";
      for (const produto of produtos) {
        const botao = document.createElement("button");
        botao.type = "button";
        const situacao = produto.ativo ? `${produto.saldo} un` : "Inativo";
        botao.textContent = `${produto.descricao} (${produto.ean}) · ${situacao}`;
        botao.addEventListener("click", () => {
          resultados.replaceChildren();
          selecionar(produto.ean);
        });
        resultados.append(botao);
      }
    } catch {
      if (!controle.signal.aborted) resultados.textContent = "Erro ao buscar produtos.";
    }
  });
}

function valorMonetario(texto) {
  const valor = texto.trim();
  if (/^(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+),[0-9]{1,2}$/.test(valor)) {
    return Number(valor.replaceAll(".", "").replace(",", "."));
  }
  return /^[0-9]+(?:\.[0-9]{1,2})?$/.test(valor) ? Number(valor) : NaN;
}

function quantidadeInteira(texto, minimo = 1) {
  const valor = /^[0-9]{1,10}$/.test(texto) ? Number(texto) : NaN;
  return valor >= minimo && valor <= 2147483647 ? valor : NaN;
}

function iniciarEnvioLista(formulario, campoItens, obterItens, mostrarAviso, avisoVazio) {
  formulario.addEventListener("submit", async (evento) => {
    evento.preventDefault();
    if (formulario.getAttribute("aria-busy") === "true") return;
    mostrarAviso("");
    const itens = obterItens();
    if (itens.length === 0) {
      mostrarAviso(avisoVazio);
      return;
    }

    campoItens.value = JSON.stringify(itens);
    const dados = new FormData(formulario, evento.submitter ?? undefined);
    const campos = Array.from(formulario.elements).filter((campo) => !campo.disabled);
    formulario.setAttribute("aria-busy", "true");
    campos.forEach((campo) => { campo.disabled = true; });
    let navegando = false;
    try {
      const resposta = await fetch(formulario.action, {
        method: "POST",
        headers: { "Accept": "application/json" },
        body: dados,
        redirect: "manual",
      });
      if (resposta.type === "opaqueredirect" || [401, 403].includes(resposta.status)) {
        mostrarAviso("Seu acesso mudou. Entre novamente para continuar.");
        return;
      }
      if (resposta.status === 413) {
        mostrarAviso("A lista é grande demais para um único envio. Reduza o número de itens e tente novamente.");
        return;
      }
      const resultado = await resposta.json();
      if (!resposta.ok) {
        mostrarAviso(resultado.mensagem || "Não foi possível registrar a lista. Tente novamente.");
        return;
      }
      if (!resultado.destino) throw new Error();
      window.location.assign(resultado.destino);
      navegando = true;
    } catch {
      mostrarAviso("Não foi possível confirmar o resultado do envio. Tente novamente.");
    } finally {
      if (!navegando) {
        formulario.removeAttribute("aria-busy");
        campos.forEach((campo) => { campo.disabled = false; });
      }
    }
  });
}
