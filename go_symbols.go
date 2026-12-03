// Command go_symbols reads Go source text from stdin without loading any project package.
package main

import (
	"encoding/json"
	"go/ast"
	"go/build"
	"go/parser"
	"go/token"
	"io"
	"os"
	"path"
	"strconv"
	"strings"
)

type sourceFile struct {
	path string
	tree *ast.File
}

func receiverType(expr ast.Expr) string {
	switch node := expr.(type) {
	case *ast.Ident:
		return node.Name
	case *ast.StarExpr:
		return receiverType(node.X)
	case *ast.ParenExpr:
		return receiverType(node.X)
	case *ast.IndexExpr:
		return receiverType(node.X)
	case *ast.IndexListExpr:
		return receiverType(node.X)
	}
	return ""
}

func packageNames(files []sourceFile, output map[string][]string) {
	types := make(map[string]bool)
	pkg := files[0].tree.Name.Name
	if pkg == "main" || pkg == "_" {
		return
	}
	for _, file := range files {
		if file.tree.Name.Name != pkg {
			return
		}
		for _, declaration := range file.tree.Decls {
			group, ok := declaration.(*ast.GenDecl)
			if !ok || group.Tok != token.TYPE {
				continue
			}
			for _, spec := range group.Specs {
				name := spec.(*ast.TypeSpec).Name
				if name.IsExported() {
					types[name.Name] = true
				}
			}
		}
	}
	for _, file := range files {
		for _, declaration := range file.tree.Decls {
			switch decl := declaration.(type) {
			case *ast.GenDecl:
				if decl.Tok == token.TYPE {
					for _, spec := range decl.Specs {
						name := spec.(*ast.TypeSpec).Name
						if name.IsExported() {
							output[file.path] = append(output[file.path], pkg+"."+name.Name)
						}
					}
				}
			case *ast.FuncDecl:
				if !decl.Name.IsExported() {
					continue
				}
				prefix := pkg + "."
				if decl.Recv != nil {
					if len(decl.Recv.List) != 1 {
						continue
					}
					receiver := receiverType(decl.Recv.List[0].Type)
					if !types[receiver] {
						continue
					}
					prefix += receiver + "."
				}
				output[file.path] = append(output[file.path], prefix+decl.Name.Name)
			}
		}
	}
}

func main() {
	var sources map[string]string
	if json.NewDecoder(os.Stdin).Decode(&sources) != nil {
		os.Exit(2)
	}
	output := make(map[string][]string)
	packages := make(map[string][]sourceFile)
	invalid := make(map[string]bool)
	for name, source := range sources {
		basename := path.Base(name)
		if strings.HasSuffix(basename, "_test.go") || !strings.HasSuffix(basename, ".go") {
			continue
		}
		directory := path.Dir(name)
		// Match the toolchain's actual platform and default tags using only the pinned bytes.
		context := build.Default
		context.CgoEnabled = false
		context.OpenFile = func(string) (io.ReadCloser, error) {
			return io.NopCloser(strings.NewReader(source)), nil
		}
		match, err := context.MatchFile(".", basename)
		if err != nil {
			invalid[directory] = true
			continue
		}
		if !match {
			continue
		}
		tree, err := parser.ParseFile(token.NewFileSet(), name, source, parser.SkipObjectResolution)
		if err != nil {
			invalid[directory] = true
			continue
		}
		cgo := false
		for _, dependency := range tree.Imports {
			importPath, err := strconv.Unquote(dependency.Path.Value)
			if err != nil || importPath == "C" {
				cgo = true
				break
			}
		}
		if !cgo {
			packages[directory] = append(packages[directory], sourceFile{name, tree})
		}
	}
	for dir, files := range packages {
		if !invalid[dir] {
			packageNames(files, output)
		}
	}
	if json.NewEncoder(os.Stdout).Encode(output) != nil {
		os.Exit(2)
	}
}
