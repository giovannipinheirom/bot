@echo off
rem Painel do bot: instala o que faltar e abre no navegador (http://localhost:8501)
cd /d "%~dp0"
echo Instalando/conferindo bibliotecas...
py -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo.
  echo Falhou ao instalar as bibliotecas. Mande um print desta janela.
  pause
  exit /b 1
)
echo Abrindo o painel no navegador. Para fechar o painel, feche esta janela.
start "" cmd /c "timeout /t 5 >nul & start http://localhost:8501"
py -m streamlit run painel.py
pause
