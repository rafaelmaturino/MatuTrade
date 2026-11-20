# Deploy local (systemd --user)

Instalação do serviço de usuário que inicia o MatuTrade no boot:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/matutrade.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now matutrade
loginctl enable-linger "$USER"     # inicia no boot sem login
```

Comandos:

```bash
systemctl --user status matutrade
journalctl --user -u matutrade -f
systemctl --user restart matutrade
systemctl --user disable --now matutrade
```

O auto-start do trading é controlado no `.env`:

```env
LIGHTER_AUTO_START=true
LIGHTER_SYMBOLS=BTCUSDT
```

Dashboard: http://127.0.0.1:8100 (somente local).
