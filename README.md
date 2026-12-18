# OpenVPN GUI (Ubuntu)

Aplicativo gráfico em GTK3 para conectar à sua VPN usando um arquivo `.ovpn` e suas credenciais diárias, sem precisar manter o terminal aberto.

## Recursos

- Seleção do arquivo `.ovpn` (salva automaticamente o último arquivo usado).
- Campos de **Usuário** e **Senha** com opção de lembrar usuário e/ou senha.
- Execução em segundo plano (`--daemon`) via `pkexec` (janela gráfica de senha de administrador do Ubuntu, sem terminal).
- Desconexão rápida via interface de gerenciamento do OpenVPN.
- Visualizador de logs em tempo real e notificações na área de trabalho.
- Se fechar a janela mantendo a VPN em segundo plano, ao abrir o app novamente ele reconecta à sessão ativa.

## Como usar

1. Abra o menu de aplicativos do Ubuntu e procure por **OpenVPN** (atalho instalado em `~/.local/share/applications/openvpn-gui.desktop`), ou execute:
   ```bash
   python3 /home/skywalker/.gemini/antigravity/scratch/openvpn-gui/main.py
   ```
2. Selecione seu arquivo `.ovpn`.
3. Digite seu usuário e senha e clique em **Conectar**.
