import os

base_path=r"C:\Users\MADHAVAN MADDY\Downloads\Agrithm\rag_data_llm"
all_text=""
output_file=r"C:\Users\MADHAVAN MADDY\Downloads\Agrithm\rag_data_llm\data.txt"
with open(output_file,'w',encoding='utf-8') as out:
    for root,dirs,files in os.walk(base_path):
        for file in files:
            if file.endswith(".txt"):
                file_path=os.path.join(root,file)
                with open(file_path,'r',encoding='utf-8') as f:
                    text=f.read()
                    out.write(text+'\n')

                