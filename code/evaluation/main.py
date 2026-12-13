"""Convenience module entry point for the evaluator."""
from code.evaluation.evaluator import evaluate

if __name__ == '__main__':
    results=evaluate()
    print(f'Evaluated {len(results)} cases.')
