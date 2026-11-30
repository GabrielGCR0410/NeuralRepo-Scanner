// Exporta o pseudo-C de TODAS as funcoes do programa analisado para um arquivo
// unico <arg0>/decompiled.c. Rodado em modo headless pelo native_decompiler.py
// (Pendencia 1 — descompilacao de binario nativo C/C++/Rust/Go).
//
// HONESTIDADE: o resultado e pseudo-C SINTETICO do Ghidra (FUN_00401000, etc.),
// nao a fonte original. E melhor que um Inventario vazio, mas o router deixa isso
// explicito na nota de fallback.
//
// Invocacao (montada em native_decompiler.decompile):
//   analyzeHeadless <proj_loc> nr_decomp -import <bin> \
//     -scriptPath <dir deste .java> -postScript ExportDecompiledC.java <out_dir> \
//     -deleteProject
//
// Fail-secure: qualquer erro e logado e o script retorna sem levantar; o wrapper
// conta os .c emitidos e, com zero, degrada para o Inventario honesto.
//@category NeuralRepo
//@keybinding
//@menupath
//@toolbar

import java.io.File;
import java.io.PrintWriter;

import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionManager;
import ghidra.util.task.ConsoleTaskMonitor;

public class ExportDecompiledC extends GhidraScript {

    // Teto por funcao para o decompiler nao travar em funcao patologica.
    private static final int DECOMP_TIMEOUT_S = 60;

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length < 1 || args[0] == null || args[0].isEmpty()) {
            println("ExportDecompiledC: faltou o diretorio de saida (arg0)");
            return;
        }

        File outDir = new File(args[0]);
        outDir.mkdirs();
        File outFile = new File(outDir, "decompiled.c");

        DecompInterface decomp = new DecompInterface();
        try {
            decomp.openProgram(currentProgram);
            ConsoleTaskMonitor mon = new ConsoleTaskMonitor();
            FunctionManager fm = currentProgram.getFunctionManager();

            int total = 0;
            int ok = 0;
            try (PrintWriter pw = new PrintWriter(outFile, "UTF-8")) {
                pw.println("/* Pseudo-C recuperado por Ghidra (NeuralRepo Scanner). */");
                pw.println("/* SINTETICO: nomes FUN_/DAT_ sao do decompiler, nao a fonte original. */");
                pw.println("/* Programa: " + currentProgram.getName() + " */");
                pw.println();

                for (Function f : fm.getFunctions(true)) {
                    if (monitor.isCancelled()) {
                        break;
                    }
                    total++;
                    try {
                        DecompileResults dr = decomp.decompileFunction(f, DECOMP_TIMEOUT_S, mon);
                        if (dr != null && dr.decompileCompleted()) {
                            String c = dr.getDecompiledFunction().getC();
                            if (c != null && !c.isEmpty()) {
                                pw.println(c);
                                pw.println();
                                ok++;
                            }
                        }
                    } catch (Exception perFunc) {
                        // Funcao individual com erro nao aborta o lote (fail-secure).
                        println("ExportDecompiledC: falha na funcao " + f.getName()
                                + ": " + perFunc.getMessage());
                    }
                }
                pw.flush();
            }

            println("ExportDecompiledC: " + ok + "/" + total
                    + " funcoes exportadas para " + outFile.getAbsolutePath());
        } finally {
            decomp.dispose();
        }
    }
}
