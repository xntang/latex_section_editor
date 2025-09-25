# LaTeX Section Editor

**LaTeX Section Editor** is a lightweight tool designed to simplify the process of co-writing blogs, articles, or papers with an LLM (e.g., ChatGPT).  

During co-authoring, text often needs to be copied back and forth between your local editor and a ChatGPT dialog. Submitting an entire LaTeX file each time can cause issues:
1. Long response times.  
2. Incorrect or redundant content generated in the middle of the file.  

To avoid this, **LaTeX Section Editor** breaks a LaTeX project into smaller sections so each one can be edited independently. This workflow is faster, more reliable, and better suited for iterative editing with ChatGPT.

---

## Features

- **File** – Select the LaTeX driver file (e.g., `main.tex`) that pulls in all sections.  
- **TOC** – Generate a table of contents. Each section is linked to its corresponding source file.  
- **PDF** – Compile the project into a PDF. Right-click allows you to choose which LaTeX command is executed first.  

---

## Working Environment

The editor runs in your browser, making it compatible across operating systems. A backend handles LaTeX compilation into PDF, since most LLM dialog sessions cannot compile LaTeX directly.

You’ll need a LaTeX distribution installed locally (e.g., [MiKTeX](https://miktex.org/)). At minimum, the following commands are required:

- `xelatex` – generate PDF files  
- `bibtex` – generate bibliography indexes  

**Example setup (Windows 11):**  
1. Install **WSL** (Windows Subsystem for Linux).  
2. Install **Ubuntu** inside WSL.  
3. Install **MiKTeX** in Ubuntu.  

---

## Running the Editor

1. Start the backend web server from a terminal:
   ```bash
   ./latex_section_editor
2. Open a browser and visit: 
   http://127.0.0.1:5000

